/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include "clang/AST/RecursiveASTVisitor.h"
#include "clang/AST/ParentMapContext.h"
#include "clang/Frontend/CompilerInstance.h"
#include "clang/Frontend/FrontendAction.h"
#include "clang/Lex/Preprocessor.h"
#include "clang/Tooling/Tooling.h"
#include "clang/Basic/TargetInfo.h"
#include "clang/Basic/Version.h"
#include "llvm/Support/raw_ostream.h"
using namespace clang;
namespace wamr {
const Expr *
strip(const Expr *e)
{
    while (e) {
        if (auto *x = dyn_cast<CastExpr>(e))
            e = x->getSubExpr();
        else if (auto *x = dyn_cast<ParenExpr>(e))
            e = x->getSubExpr();
        else if (auto *x = dyn_cast<ConstantExpr>(e))
            e = x->getSubExpr();
        else
            break;
    }
    return e;
}
const ValueDecl *
reference(const Expr *e)
{
    e = strip(e);
    if (auto *u = dyn_cast_or_null<UnaryOperator>(e))
        return reference(u->getSubExpr());
    if (auto *d = dyn_cast_or_null<DeclRefExpr>(e))
        return d->getDecl();
    return nullptr;
}
// Follow constant string aliases without confusing an empty string with NULL.
static const StringLiteral *
stringLiteral(const Expr *e, unsigned depth = 0)
{
    if (depth > 20)
        return nullptr;
    e = strip(e);
    if (auto *literal = dyn_cast_or_null<StringLiteral>(e))
        return literal;
    if (auto *variable = dyn_cast_or_null<VarDecl>(reference(e)))
        return stringLiteral(variable->getInit(), depth + 1);
    return nullptr;
}
std::string
stringValue(const Expr *e)
{
    auto *literal = stringLiteral(e);
    return literal ? literal->getString().str() : "";
}
llvm::json::Value
constant(ASTContext &ctx, const Expr *e)
{
    Expr::EvalResult result;
    if (e && e->EvaluateAsInt(result, ctx)
        && result.Val.getInt().isSignedIntN(64))
        return result.Val.getInt().getSExtValue();
    return nullptr;
}
static bool
nativeType(QualType q)
{
    auto *r = q->getAs<RecordType>();
    if (!r || r->getDecl()->getName() != "NativeSymbol")
        return false;
    auto *d = r->getDecl()->getDefinition();
    if (!d)
        return false;
    std::vector<std::string> fields;
    for (auto *f : d->fields())
        fields.push_back(f->getNameAsString());
    return fields
           == std::vector<std::string>{ "symbol", "func_ptr", "signature",
                                        "attachment" };
}
class FactsVisitor : public RecursiveASTVisitor<FactsVisitor>
{
    ASTContext &ctx;
    llvm::json::Object &out;
    std::map<std::string, const FunctionDecl *> funcs;
    std::set<const RecordDecl *> records;
    std::set<std::string> dependencies;
    std::set<std::string> dynamicTables;
    std::set<std::string> externalTables;
    std::set<const ValueDecl *> unstable;
    llvm::json::Array tables, calls, getters, edges;
    const FunctionDecl *caller = nullptr;
    std::map<const ValueDecl *, const Expr *> aliases;
    std::map<const ValueDecl *, std::string> getterAliases;
    std::map<const ValueDecl *, std::map<std::string, const Expr *>> initFields;
    std::string getterTable, getterModule;
    llvm::json::Value getterCount = nullptr;
    int tableParam = -1;
    bool getterDynamic = false;
    // Return whether execution is conditional and whether every guard is
    // count>0.
    std::pair<bool, bool> executionGuards(const Stmt *child,
                                          const Expr *count = nullptr)
    {
        bool conditional = false, countOnly = true;
        for (unsigned depth = 0; depth < 100; ++depth) {
            auto parents = ctx.getParents(*child);
            if (parents.empty())
                break;
            auto *parent = parents[0].get<Stmt>();
            if (!parent)
                break;
            if (auto *branch = dyn_cast<IfStmt>(parent)) {
                if (child != branch->getCond()) {
                    conditional = true;
                    countOnly &=
                        child == branch->getThen()
                        && positiveCountGuard(branch->getCond(), count);
                }
            }
            if (auto *binary = dyn_cast<BinaryOperator>(parent)) {
                if (binary->isLogicalOp() && child == binary->getRHS()) {
                    conditional = true;
                    countOnly &= binary->getOpcode() == BO_LAnd
                                 && positiveCountGuard(binary->getLHS(), count);
                }
            }
            if (isa<WhileStmt, ForStmt, DoStmt, SwitchStmt,
                    ConditionalOperator>(parent)) {
                conditional = true;
                countOnly = false;
            }
            child = parent;
        }
        return { conditional, conditional && countOnly };
    }
    bool referencesUnstable(const Stmt *stmt, unsigned depth = 0)
    {
        if (!stmt || depth > 30)
            return false;
        if (auto *d = dyn_cast<DeclRefExpr>(stmt))
            if (unstable.count(d->getDecl()))
                return true;
        for (auto *child : stmt->children())
            if (referencesUnstable(child, depth + 1))
                return true;
        return false;
    }
    std::string touchedTable(const Expr *e, unsigned depth = 0)
    {
        if (!e || depth > 30)
            return "";
        auto name = tableName(e);
        if (!name.empty())
            return name;
        for (auto *child : e->children())
            if (auto *expr = dyn_cast_or_null<Expr>(child)) {
                name = touchedTable(expr, depth + 1);
                if (!name.empty())
                    return name;
            }
        return "";
    }
    const Expr *resolve(const Expr *e, unsigned n = 0)
    {
        if (n > 20)
            return e;
        e = strip(e);
        auto *v = reference(e);
        if (v) {
            if (ctx.getAsArrayType(v->getType()))
                return e;
            if (aliases.count(v) && aliases[v] != e)
                return resolve(aliases[v], n + 1);
            if (auto *var = dyn_cast<VarDecl>(v))
                if (var->hasInit() && var->getInit() != e)
                    return resolve(var->getInit(), n + 1);
        }
        return e;
    }
    std::string tableName(const Expr *e)
    {
        e = resolve(e);
        auto *v = reference(e);
        if (!v)
            return "";
        QualType q = v->getType();
        if (auto *a = ctx.getAsArrayType(q))
            if (nativeType(a->getElementType()))
                return v->getNameAsString();
        return "";
    }
    std::string getterName(const Expr *e)
    {
        if (auto *d = reference(e))
            if (getterAliases.count(d))
                return getterAliases[d];
        e = resolve(e);
        if (auto *c = dyn_cast_or_null<CallExpr>(e))
            if (auto *f = c->getDirectCallee())
                return f->getNameAsString();
        return "";
    }
    bool positiveCountGuard(const Expr *condition, const Expr *count)
    {
        auto *b = dyn_cast_or_null<BinaryOperator>(strip(condition));
        if (!b || (b->getOpcode() != BO_GT && b->getOpcode() != BO_NE))
            return false;
        auto zero = constant(ctx, b->getRHS()).getAsInteger();
        return zero && *zero == 0 && reference(b->getLHS())
               && reference(b->getLHS()) == reference(count);
    }
    void emitCall(const CallExpr *c, const std::string &function,
                  const Expr *module, const Expr *table, const Expr *count,
                  const std::string &mode, bool initUnknown = false)
    {
        std::string tn = tableName(table), gn = getterName(table);
        llvm::json::Object item{
            { "caller", caller ? caller->getNameAsString() : "" },
            { "function", function },
            { "module", nullptr },
            { "table", nullptr },
            { "count", constant(ctx, resolve(count)) },
            { "mode", mode },
            { "getter", nullptr },
            { "location", location(ctx, c->getExprLoc()) }
        };
        auto [conditional, countGuard] = executionGuards(c, count);
        item["conditional"] = conditional;
        item["count_guard"] = countGuard;
        item["unresolved"] = initUnknown || referencesUnstable(module)
                             || referencesUnstable(table)
                             || referencesUnstable(count);
        std::string mn = stringValue(resolve(module));
        if (!mn.empty())
            item["module"] = mn;
        if (!tn.empty())
            item["table"] = tn;
        if (!gn.empty())
            item["getter"] = gn;
        calls.push_back(std::move(item));
    }

  public:
    FactsVisitor(ASTContext &ctx, llvm::json::Object &out)
      : ctx(ctx)
      , out(out)
    {
    }
    bool TraverseFunctionDecl(FunctionDecl *f)
    {
        auto *previous = caller;
        caller = f;
        getterDynamic = false;
        getterTable.clear();
        getterModule.clear();
        getterCount = nullptr;
        tableParam = -1;
        bool ok = RecursiveASTVisitor::TraverseFunctionDecl(f);
        if (!getterTable.empty() && f->hasBody()) {
            llvm::json::Object g{
                { "function", f->getNameAsString() },
                { "function_name", f->getNameAsString() },
                { "table", getterTable.empty()
                               ? llvm::json::Value(nullptr)
                               : llvm::json::Value(getterTable) },
                { "count", std::move(getterCount) },
                { "module", getterModule.empty()
                                ? llvm::json::Value(nullptr)
                                : llvm::json::Value(getterModule) },
                { "table_param", tableParam < 0
                                     ? llvm::json::Value(nullptr)
                                     : llvm::json::Value(tableParam) },
                { "internal", f->getFormalLinkage() == Linkage::Internal },
                { "location", location(ctx, f->getLocation()) }
            };
            g["unresolved"] = getterDynamic;
            getters.push_back(std::move(g));
        }
        caller = previous;
        return ok;
    }
    bool VisitStmt(Stmt *statement)
    {
        getterDynamic |=
            isa<IfStmt, ForStmt, WhileStmt, DoStmt, SwitchStmt>(statement);
        return true;
    }
    bool VisitFunctionDecl(FunctionDecl *f)
    {
        if (f->isImplicit())
            return true;
        auto key = functionId(ctx, f);
        if (!funcs.count(key) || f->isThisDeclarationADefinition())
            funcs[key] = f;
        return true;
    }
    bool VisitRecordDecl(RecordDecl *r)
    {
        if (r->isCompleteDefinition() && !r->isDependentType())
            records.insert(cast<RecordDecl>(r->getCanonicalDecl()));
        return true;
    }
    bool VisitVarDecl(VarDecl *v)
    {
        if (auto *array = ctx.getAsArrayType(v->getType()))
            if (nativeType(array->getElementType())
                && v->getFormalLinkage() == Linkage::External)
                externalTables.insert(v->getNameAsString());
        if (v->hasInit()) {
            aliases[v] = v->getInit();
            if (auto *l = dyn_cast_or_null<InitListExpr>(strip(v->getInit()))) {
                if (auto *r = v->getType()->getAs<RecordType>()) {
                    auto *d = r->getDecl()->getDefinition();
                    if (d) {
                        unsigned i = 0;
                        for (auto *f : d->fields()) {
                            if (i < l->getNumInits())
                                initFields[v][f->getNameAsString()] =
                                    l->getInit(i);
                            ++i;
                        }
                    }
                }
            }
        }
        auto *a = ctx.getAsArrayType(v->getType());
        if (!a || !nativeType(a->getElementType()) || !v->hasInit())
            return true;
        auto *list = dyn_cast_or_null<InitListExpr>(strip(v->getInit()));
        if (!list)
            return true;
        if (list->isSyntacticForm() && list->getSemanticForm())
            list = list->getSemanticForm();
        llvm::json::Array rows;
        unsigned extent = list->getNumInits();
        if (auto *fixed = ctx.getAsConstantArrayType(v->getType()))
            extent = fixed->getSize().getLimitedValue();
        for (unsigned i = 0; i < extent; ++i) {
            auto *e = i < list->getNumInits() ? list->getInit(i)
                                              : list->getArrayFiller();
            auto *row = dyn_cast_or_null<InitListExpr>(strip(e));
            llvm::json::Object item{ { "index", i },
                                     { "name", nullptr },
                                     { "function", nullptr },
                                     { "signature", nullptr },
                                     { "signature_known", false },
                                     { "signature_state", "unresolved" },
                                     { "attachment", false },
                                     { "location",
                                       e ? location(ctx, e->getExprLoc())
                                         : location(ctx, v->getLocation()) } };
            if (row && row->getNumInits() >= 3) {
                auto name = stringValue(row->getInit(0));
                if (!name.empty())
                    item["name"] = name;
                auto *f =
                    dyn_cast_or_null<FunctionDecl>(reference(row->getInit(1)));
                if (f) {
                    item["function"] = f->getNameAsString();
                    item["function_id"] = functionId(ctx, f);
                }
                else
                    item["reason"] = "function pointer is not a statically "
                                     "resolved declaration";
                const Expr *signature = strip(row->getInit(2));
                if (auto *literal = stringLiteral(signature)) {
                    auto text = literal->getString().str();
                    item["signature"] = text;
                    item["signature_known"] = true;
                    item["signature_state"] =
                        text.empty() ? "empty" : "present";
                }
                else if (signature->isNullPointerConstant(
                             ctx, Expr::NPC_ValueDependentIsNotNull)) {
                    item["signature_known"] = true;
                    item["signature_state"] = "null";
                }
                else
                    item["signature_unknown"] = true;
                if (row->getNumInits() > 3)
                    item["attachment"] =
                        !row->getInit(3)->isNullPointerConstant(
                            ctx, Expr::NPC_ValueDependentIsNotNull);
                item["spelling_location"] = location(
                    ctx,
                    ctx.getSourceManager().getSpellingLoc(e->getExprLoc()));
            }
            else
                item["reason"] = "nonconstant native symbol row";
            rows.push_back(std::move(item));
        }
        tables.push_back(llvm::json::Object{
            { "name", v->getNameAsString() },
            { "internal", v->getFormalLinkage() != Linkage::External },
            { "rows", std::move(rows) },
            { "location", location(ctx, v->getLocation()) } });
        return true;
    }
    bool VisitBinaryOperator(BinaryOperator *b)
    {
        if (!b->isAssignmentOp())
            return true;
        auto *lhs = strip(b->getLHS());
        auto touched = touchedTable(lhs);
        if (!touched.empty())
            dynamicTables.insert(touched);
        if (auto *d = dyn_cast_or_null<DeclRefExpr>(lhs)) {
            if (executionGuards(b).first || referencesUnstable(b->getRHS()))
                unstable.insert(d->getDecl());
            aliases[d->getDecl()] = b->getRHS();
        }
        if (auto *m = dyn_cast_or_null<MemberExpr>(lhs)) {
            if (auto *base = reference(m->getBase())) {
                initFields[base][m->getMemberDecl()->getNameAsString()] =
                    b->getRHS();
                if (executionGuards(b).first || referencesUnstable(b->getRHS()))
                    unstable.insert(base);
            }
        }
        if (auto *u = dyn_cast_or_null<UnaryOperator>(lhs))
            if (u->getOpcode() == UO_Deref && caller) {
                if (auto *p = dyn_cast_or_null<ParmVarDecl>(
                        reference(u->getSubExpr()))) {
                    std::string t = tableName(b->getRHS());
                    if (!t.empty()) {
                        getterTable = t;
                        tableParam = p->getFunctionScopeIndex();
                    }
                    auto m = stringValue(resolve(b->getRHS()));
                    if (!m.empty())
                        getterModule = m;
                    auto c = constant(ctx, resolve(b->getRHS()));
                    if (c.getAsInteger())
                        getterCount = std::move(c);
                }
            }
        return true;
    }
    bool VisitUnaryOperator(UnaryOperator *u)
    {
        if (u->isIncrementDecrementOp()) {
            if (auto *v = reference(u->getSubExpr()))
                unstable.insert(v);
            auto table = touchedTable(u->getSubExpr());
            if (!table.empty())
                dynamicTables.insert(table);
        }
        return true;
    }
    bool VisitReturnStmt(ReturnStmt *r)
    {
        if (!caller || !r->getRetValue())
            return true;
        auto t = tableName(r->getRetValue());
        if (!t.empty()) {
            getterTable = t;
        }
        auto c = constant(ctx, resolve(r->getRetValue()));
        if (c.getAsInteger())
            getterCount = std::move(c);
        return true;
    }
    bool VisitCallExpr(CallExpr *c)
    {
        auto *f = c->getDirectCallee();
        if (!f)
            return true;
        std::string name = f->getNameAsString();
        edges.push_back(llvm::json::Object{
            { "caller", caller ? caller->getNameAsString() : "" },
            { "function", name },
            { "function_id", functionId(ctx, f) },
            { "internal", f->getFormalLinkage() == Linkage::Internal },
            { "location", location(ctx, c->getExprLoc()) } });
        bool fullInit = name == "wasm_runtime_full_init";
        bool registration = name == "wasm_runtime_register_natives"
                            || name == "wasm_native_register_natives"
                            || name == "wasm_runtime_register_natives_raw"
                            || name == "wasm_native_register_natives_raw"
                            || fullInit;
        bool getter = f->getReturnType()->isPointerType()
                      && nativeType(f->getReturnType()->getPointeeType());
        for (auto *p : f->parameters()) {
            auto q = p->getType();
            if (q->isPointerType() && q->getPointeeType()->isPointerType()
                && nativeType(q->getPointeeType()->getPointeeType()))
                getter = true;
        }
        for (unsigned i = 0; i < c->getNumArgs(); i++) {
            auto *address =
                dyn_cast_or_null<UnaryOperator>(strip(c->getArg(i)));
            auto *variable = address && address->getOpcode() == UO_AddrOf
                                 ? reference(address->getSubExpr())
                                 : nullptr;
            if (variable && variable->getType()->isPointerType()
                && nativeType(variable->getType()->getPointeeType()))
                getterAliases[variable] = name;
            if (registration)
                continue;
            auto table = touchedTable(c->getArg(i));
            if (!table.empty())
                dynamicTables.insert(table);
            if (getter || !variable)
                continue;
            bool zeroInit = false;
            if (name == "memset" && i == 0 && c->getNumArgs() == 3) {
                auto zero = constant(ctx, c->getArg(1)).getAsInteger();
                auto extent = constant(ctx, c->getArg(2)).getAsInteger();
                zeroInit = zero && *zero == 0 && extent
                           && !variable->getType()->isIncompleteType()
                           && *extent
                                  == ctx.getTypeSizeInChars(variable->getType())
                                         .getQuantity();
            }
            if (zeroInit) {
                initFields.erase(variable);
                unstable.erase(variable);
            }
            else
                unstable.insert(variable);
        }
        if (registration && !fullInit && c->getNumArgs() >= 3)
            emitCall(c, name, c->getArg(0), c->getArg(1), c->getArg(2),
                     name.find("_raw") != std::string::npos ? "raw" : "normal");
        if (fullInit && c->getNumArgs()) {
            auto *v = reference(c->getArg(0));
            if (v && initFields.count(v)) {
                auto &fields = initFields[v];
                if (fields.count("native_symbols"))
                    emitCall(c, name, fields["native_module_name"],
                             fields["native_symbols"],
                             fields["n_native_symbols"], "normal",
                             unstable.count(v));
            }
        }
        return true;
    }
    void finish()
    {
        llvm::json::Array fs, rs, gs, deps;
        for (auto [name, f] : funcs) {
            auto fact = functionFact(ctx, f);
            if (!f->hasBody()
                && !ctx.getSourceManager().isInSystemHeader(f->getLocation())) {
                auto module = fact.getString("module");
                auto field = fact.getString("field");
                gs.push_back(llvm::json::Object{
                    { "function", f->getNameAsString() },
                    { "module", module ? module->str() : "env" },
                    { "field", field ? field->str() : f->getNameAsString() },
                    { "location", location(ctx, f->getLocation()) } });
            }
            fs.push_back(std::move(fact));
        }
        std::vector<const RecordDecl *> sorted(records.begin(), records.end());
        std::sort(sorted.begin(), sorted.end(), [&](auto *a, auto *b) {
            return recordId(ctx, a) < recordId(ctx, b);
        });
        for (auto *r : sorted)
            rs.push_back(recordFact(ctx, r));
        // Include every opened file, including headers containing macros only.
        for (auto it = ctx.getSourceManager().fileinfo_begin();
             it != ctx.getSourceManager().fileinfo_end(); ++it)
            dependencies.insert(it->first.getName().str());
        for (auto &p : dependencies)
            deps.push_back(p);
        out["target"] = ctx.getTargetInfo().getTriple().str();
        out["endian"] = ctx.getTargetInfo().isBigEndian() ? "big" : "little";
        out["clang_version"] = getClangFullVersion();
        llvm::json::Array dynamic;
        for (auto &name : dynamicTables)
            if (externalTables.count(name))
                dynamic.push_back(name);
        out["dynamic_tables"] = std::move(dynamic);
        for (auto &table : tables)
            if (auto name = table.getAsObject()->getString("name"))
                if (dynamicTables.count(name->str())) {
                    (*table.getAsObject())["dynamic"] = true;
                    (*table.getAsObject())["reason"] =
                        "table storage is modified or passed to an unanalyzed "
                        "function";
                }
        out["functions"] = std::move(fs);
        out["records"] = std::move(rs);
        out["tables"] = std::move(tables);
        out["registration_calls"] = std::move(calls);
        out["getters"] = std::move(getters);
        out["call_edges"] = std::move(edges);
        out["guest_declarations"] = std::move(gs);
        out["dependencies"] = std::move(deps);
    }
};
class Consumer : public ASTConsumer
{
    llvm::json::Object &out;
    Preprocessor &preprocessor;

    std::optional<bool> macroBoolean(IdentifierInfo *identifier,
                                     unsigned depth = 0)
    {
        if (depth > 20)
            return std::nullopt;
        auto *macro =
            preprocessor.getMacroDefinition(identifier).getMacroInfo();
        if (!macro || macro->isFunctionLike())
            return std::nullopt;
        const Token *value = nullptr;
        for (const auto &token : macro->tokens()) {
            if (token.is(tok::l_paren) || token.is(tok::r_paren))
                continue;
            if (value)
                return std::nullopt;
            value = &token;
        }
        if (!value)
            return std::nullopt;
        if (value->is(tok::identifier))
            return macroBoolean(value->getIdentifierInfo(), depth + 1);
        if (!value->is(tok::numeric_constant))
            return std::nullopt;
        std::string spelling = preprocessor.getSpelling(*value);
        while (!spelling.empty()
               && (spelling.back() == 'u' || spelling.back() == 'U'
                   || spelling.back() == 'l' || spelling.back() == 'L'))
            spelling.pop_back();
        uint64_t integer;
        if (llvm::StringRef(spelling).getAsInteger(0, integer))
            return std::nullopt;
        return integer != 0;
    }

  public:
    explicit Consumer(llvm::json::Object &o, Preprocessor &pp)
      : out(o)
      , preprocessor(pp)
    {
    }
    void HandleTranslationUnit(ASTContext &ctx) override
    {
        FactsVisitor visitor(ctx, out);
        visitor.TraverseDecl(ctx.getTranslationUnitDecl());
        if (!ctx.getDiagnostics().hasErrorOccurred()) {
            visitor.finish();
            llvm::json::Object features;
            for (auto name :
                 { "WASM_ENABLE_REF_TYPES", "WASM_ENABLE_GC",
                   "WASM_ENABLE_STRINGREF", "WASM_ENABLE_MEMORY64" }) {
                auto *identifier = preprocessor.getIdentifierInfo(name);
                if (preprocessor.getMacroDefinition(identifier)
                        .getMacroInfo()) {
                    auto value = macroBoolean(identifier);
                    features[name] = value ? llvm::json::Value((int)*value)
                                           : llvm::json::Value(nullptr);
                }
            }
            out["feature_macros"] = std::move(features);
        }
    }
};
class Action : public ASTFrontendAction
{
    llvm::json::Object &out;

  public:
    explicit Action(llvm::json::Object &o)
      : out(o)
    {
    }
    std::unique_ptr<ASTConsumer> CreateASTConsumer(CompilerInstance &compiler,
                                                   llvm::StringRef) override
    {
        return std::make_unique<Consumer>(out, compiler.getPreprocessor());
    }
};
class Factory : public tooling::FrontendActionFactory
{
    llvm::json::Object &out;

  public:
    explicit Factory(llvm::json::Object &o)
      : out(o)
    {
    }
    std::unique_ptr<FrontendAction> create() override
    {
        return std::make_unique<Action>(out);
    }
};
}
std::unique_ptr<clang::tooling::FrontendActionFactory>
makeFactAction(llvm::json::Object &out)
{
    return std::make_unique<wamr::Factory>(out);
}
