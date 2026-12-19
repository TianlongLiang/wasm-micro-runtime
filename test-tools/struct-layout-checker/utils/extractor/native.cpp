/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include <functional>
#include "clang/AST/RecursiveASTVisitor.h"
#include "clang/AST/Attr.h"
#include "clang/AST/ParentMapContext.h"
#include "clang/Frontend/CompilerInstance.h"
#include "clang/Frontend/FrontendAction.h"
#include "clang/Lex/Preprocessor.h"
#include "clang/Tooling/Tooling.h"
#include "clang/Basic/TargetInfo.h"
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
static bool
nativeType(QualType q);

// Collect storage mutations before reading string initializers. A table can
// precede the function that changes one of its backing strings.
class StringMutations : public RecursiveASTVisitor<StringMutations>
{
    std::map<const Decl *, std::set<const Decl *>> aliases;
    std::set<const Decl *> storage;

    void references(const Stmt *stmt, std::set<const Decl *> &out)
    {
        if (!stmt)
            return;
        if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
            if (isa<VarDecl>(ref->getDecl()))
                out.insert(ref->getDecl()->getCanonicalDecl());
        for (auto *child : stmt->children())
            references(child, out);
    }
    void write(const Expr *expr)
    {
        expr = strip(expr);
        if (auto *ref = dyn_cast_or_null<DeclRefExpr>(expr))
            invalid.insert(ref->getDecl()->getCanonicalDecl());
        else
            references(expr, storage);
    }

  public:
    std::set<const Decl *> invalid;
    bool VisitVarDecl(VarDecl *decl)
    {
        auto type = decl->getType();
        if ((type->isPointerType() || type->isArrayType())
            && decl->getFormalLinkage() == Linkage::External
            && !type.isConstQualified())
            invalid.insert(decl->getCanonicalDecl());
        if (decl->hasInit()
            && (type->isPointerType() || type->isRecordType()
                || type->isArrayType()))
            references(decl->getInit(), aliases[decl->getCanonicalDecl()]);
        return true;
    }
    bool VisitBinaryOperator(BinaryOperator *op)
    {
        if (op->isAssignmentOp()) {
            write(op->getLHS());
            if (op->getLHS()->getType()->isPointerType()) {
                std::set<const Decl *> targets;
                references(op->getLHS(), targets);
                for (auto *target : targets)
                    references(op->getRHS(), aliases[target]);
            }
        }
        return true;
    }
    bool VisitUnaryOperator(UnaryOperator *op)
    {
        if (op->isIncrementDecrementOp()
            || (op->getOpcode() == UO_AddrOf
                && op->getSubExpr()->getType()->isPointerType()))
            write(op->getSubExpr());
        return true;
    }
    bool VisitCallExpr(CallExpr *call)
    {
        auto *callee = call->getDirectCallee();
        auto name = callee ? callee->getNameAsString() : "";
        if (name == "wasm_runtime_register_natives"
            || name == "wasm_native_register_natives"
            || name == "wasm_runtime_register_natives_raw"
            || name == "wasm_native_register_natives_raw"
            || name == "wasm_runtime_full_init")
            return true;
        // The main visitor proves forwarding helpers and rejects unknown
        // table consumers. Keep their original string storage for that proof.
        if (call->getNumArgs() == 3
            && call->getArg(0)->getType()->isPointerType()
            && call->getArg(1)->getType()->isPointerType()
            && nativeType(call->getArg(1)->getType()->getPointeeType())
            && call->getArg(2)->getType()->isIntegerType())
            return true;
        for (auto *arg : call->arguments()) {
            auto q = arg->getType();
            if (!q->isPointerType())
                continue;
            // The conversion to const char * does not make a mutable array
            // immutable. An unknown callee may retain or cast that address.
            auto *address = dyn_cast_or_null<UnaryOperator>(strip(arg));
            if (address && address->getOpcode() == UO_AddrOf)
                write(address->getSubExpr());
            references(arg, storage);
        }
        return true;
    }
    void finish()
    {
        std::vector<const Decl *> pending(storage.begin(), storage.end());
        std::set<const Decl *> seen;
        while (!pending.empty()) {
            auto *decl = pending.back();
            pending.pop_back();
            if (!seen.insert(decl).second)
                continue;
            // Passing a pointer by value does not rewrite its slot. Follow
            // every possible initializer/assignment to its backing storage.
            auto q = cast<ValueDecl>(decl)->getType();
            if (q->isArrayType()) {
                if (auto *array = dyn_cast<ArrayType>(
                        q.getCanonicalType().getTypePtr())) {
                    if (!q.isConstQualified()
                        && !array->getElementType().isConstQualified())
                        invalid.insert(decl);
                }
            }
            for (auto *alias : aliases[decl])
                pending.push_back(alias);
        }
    }
};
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
    StringMutations stringMutations;
    // Follow constant string aliases without confusing an empty string with
    // NULL.
    const StringLiteral *stringLiteral(const Expr *e, unsigned depth = 0)
    {
        if (depth > 20)
            return nullptr;
        e = strip(e);
        if (auto *literal = dyn_cast_or_null<StringLiteral>(e))
            return literal->getCharByteWidth() == 1 ? literal : nullptr;
        if (auto *variable = dyn_cast_or_null<VarDecl>(reference(e))) {
            if (stringMutations.invalid.count(variable->getCanonicalDecl())
                || variable->getType().isVolatileQualified())
                return nullptr;
            auto *literal = stringLiteral(variable->getInit(), depth + 1);
            auto q = variable->getType().getCanonicalType();
            if (literal)
                if (auto *array = dyn_cast<ConstantArrayType>(q.getTypePtr()))
                    if (array->getSize().getLimitedValue()
                        <= literal->getString().split('\0').first.size())
                        return nullptr; // The declared array has no terminating
                                        // zero.
            return literal;
        }
        return nullptr;
    }
    std::string stringValue(const Expr *e)
    {
        auto *literal = stringLiteral(e);
        return literal ? literal->getString().split('\0').first.str() : "";
    }
    ASTContext &ctx;
    llvm::json::Object &out;
    std::map<std::string, const FunctionDecl *> funcs;
    std::map<std::string, std::set<std::string>> functionCalls;
    std::map<std::string, std::string> forwarders, forwarderTargets;
    std::set<const RecordDecl *> records;
    std::set<std::string> dynamicTables;
    std::set<std::string> dynamicGetters;
    std::set<std::string> externalTables;
    std::set<const ValueDecl *> unstable;
    llvm::json::Array tables, calls, getters, importUses;
    const FunctionDecl *caller = nullptr;
    std::map<const ValueDecl *, const Expr *> aliases;
    std::map<const ValueDecl *, std::string> getterAliases, countGetterAliases;
    std::map<const ValueDecl *, std::map<std::string, const Expr *>> initFields;
    std::set<const ValueDecl *> zeroInitialized;
    std::string getterTable, getterModule;
    llvm::json::Value getterCount = nullptr;
    bool getterDynamic = false;
    bool getterNeedsLayout = false;

    // A parser using a substitute target cannot establish an arbitrary
    // constant expression. In an array count the element size cancels.
    bool portableCount(const Expr *expr, unsigned depth = 0,
                       bool inEnum = false)
    {
        if (!expr || depth > 40)
            return false;
        while (auto *parens = dyn_cast<ParenExpr>(expr))
            expr = parens->getSubExpr();
        if (auto *cast = dyn_cast<CastExpr>(expr))
            return portableCount(cast->getSubExpr(), depth + 1, inEnum);
        if (auto *wrapped = dyn_cast<ConstantExpr>(expr))
            return portableCount(wrapped->getSubExpr(), depth + 1, inEnum);
        if (isa<IntegerLiteral, CharacterLiteral>(expr))
            return true;
        if (auto *ref = dyn_cast<DeclRefExpr>(expr)) {
            if (auto *enumerator = dyn_cast<EnumConstantDecl>(ref->getDecl())) {
                // Implicit enumerators depend on the preceding initializer.
                const Expr *init = nullptr;
                for (auto *decl : enumerator->getDeclContext()->decls()) {
                    auto *e = dyn_cast<EnumConstantDecl>(decl);
                    if (e && e->getInitExpr())
                        init = e->getInitExpr();
                    if (e == enumerator)
                        return !init || portableCount(init, depth + 1, true);
                }
            }
            auto *value = dyn_cast<VarDecl>(ref->getDecl());
            if (!value)
                return false;
            const Expr *initializer = value->getInit();
            if (value->isLocalVarDecl() && !value->isStaticLocal() && caller) {
                unsigned writes = value->hasInit();
                bool escaped = false;
                std::function<void(const Stmt *)> inspect =
                    [&](const Stmt *stmt) {
                        if (!stmt)
                            return;
                        if (auto *binary = dyn_cast<BinaryOperator>(stmt)) {
                            if (binary->isAssignmentOp()
                                && reference(binary->getLHS()) == value) {
                                ++writes;
                                if (binary->getOpcode() == BO_Assign)
                                    initializer = binary->getRHS();
                                else
                                    escaped = true;
                            }
                        }
                        if (auto *unary = dyn_cast<UnaryOperator>(stmt))
                            if (reference(unary->getSubExpr()) == value
                                && (unary->isIncrementDecrementOp()
                                    || unary->getOpcode() == UO_AddrOf))
                                escaped = true;
                        for (auto *part : stmt->children())
                            inspect(part);
                    };
                inspect(caller->getBody());
                if (escaped || writes != 1 || !initializer
                    || !ctx.getSourceManager().isBeforeInTranslationUnit(
                        initializer->getEndLoc(), expr->getBeginLoc()))
                    return false;
            }
            else if (!value->getType().isConstQualified())
                return false;
            return !value->getType().isVolatileQualified()
                   && portableCount(initializer, depth + 1, inEnum);
        }
        if (auto *unary = dyn_cast<UnaryOperator>(expr))
            return (unary->getOpcode() == UO_Plus
                    || unary->getOpcode() == UO_Minus
                    || unary->getOpcode() == UO_LNot
                    || unary->getOpcode() == UO_Not)
                   && portableCount(unary->getSubExpr(), depth + 1, inEnum);
        auto *binary = dyn_cast<BinaryOperator>(expr);
        if (!inEnum && binary && binary->getOpcode() == BO_Div) {
            auto sizeType = [](const Expr *operand) -> QualType {
                auto *size = dyn_cast<UnaryExprOrTypeTraitExpr>(
                    operand->IgnoreParenImpCasts());
                return size && size->getKind() == UETT_SizeOf
                           ? size->getTypeOfArgument()
                           : QualType();
            };
            auto numerator = sizeType(binary->getLHS());
            auto denominator = sizeType(binary->getRHS());
            if (!numerator.isNull() && !denominator.isNull())
                if (auto *array = ctx.getAsConstantArrayType(numerator)) {
                    if (!ctx.hasSameUnqualifiedType(array->getElementType(),
                                                    denominator))
                        return false;
                    auto *size = dyn_cast<UnaryExprOrTypeTraitExpr>(
                        binary->getLHS()->IgnoreParenImpCasts());
                    TypeLoc sourceType;
                    if (size->isArgumentType())
                        sourceType = size->getArgumentTypeInfo()->getTypeLoc();
                    else if (auto *variable = dyn_cast_or_null<VarDecl>(
                                 reference(size->getArgumentExpr())))
                        if (variable->getTypeSourceInfo())
                            sourceType =
                                variable->getTypeSourceInfo()->getTypeLoc();
                    if (sourceType.isNull())
                        return false;
                    sourceType = sourceType.getUnqualifiedLoc();
                    if (!sourceType.getAs<IncompleteArrayTypeLoc>().isNull())
                        return true;
                    auto arrayLoc = sourceType.getAs<ConstantArrayTypeLoc>();
                    // An omitted extent is inferred from the initializer. An
                    // explicit extent must itself be independent of layout.
                    return !arrayLoc.isNull()
                           && (!arrayLoc.getSizeExpr()
                               || portableCount(arrayLoc.getSizeExpr(),
                                                depth + 1, inEnum));
                }
        }
        if (binary && !binary->isAssignmentOp() && !binary->isCommaOp())
            return portableCount(binary->getLHS(), depth + 1, inEnum)
                   && portableCount(binary->getRHS(), depth + 1, inEnum);
        // ARRAY_SIZE implementations add a zero-valued type check. C type
        // compatibility does not depend on object layout.
        if (isa<TypeTraitExpr>(expr))
            return true;
        if (auto *size = dyn_cast<UnaryExprOrTypeTraitExpr>(expr)) {
            if (inEnum || size->getKind() != UETT_SizeOf
                || !size->isArgumentType())
                return false;
            auto loc = size->getArgumentTypeInfo()
                           ->getTypeLoc()
                           .getAs<ConstantArrayTypeLoc>();
            return !loc.isNull()
                   && loc.getTypePtr()->getElementType()->isCharType()
                   && portableCount(loc.getSizeExpr(), depth + 1, inEnum);
        }
        return false;
    }

    // Alias lookup must preserve integer conversions. Stripping a cast or
    // ignoring the declared type can turn a count of one into two providers.
    llvm::json::Value knownCount(const Expr *expr, unsigned depth = 0)
    {
        if (!expr || depth > 40 || !expr->getType()->isIntegerType())
            return nullptr;
        if (isa<ImplicitValueInitExpr>(expr))
            return (int64_t)0;
        // EvaluateAsInt alone can fold a mutable variable's initializer
        // after a getter has overwritten it through an output argument.
        if (expr->isIntegerConstantExpr(ctx))
            return constant(ctx, expr);
        auto convert = [&](llvm::json::Value value,
                           QualType type) -> llvm::json::Value {
            auto integer = value.getAsInteger();
            if (!integer || !type->isIntegerType())
                return nullptr;
            if (type->isBooleanType())
                return (int64_t)(*integer != 0);
            unsigned width = ctx.getIntWidth(type);
            llvm::APInt bits(width, (uint64_t)*integer, true);
            if (type->isSignedIntegerType())
                bits = bits.sextOrTrunc(64);
            else {
                if (bits.getActiveBits() > 63)
                    return nullptr;
                bits = bits.zextOrTrunc(64);
            }
            return bits.getSExtValue();
        };
        if (auto *parens = dyn_cast<ParenExpr>(expr))
            return knownCount(parens->getSubExpr(), depth + 1);
        if (auto *cast = dyn_cast<CastExpr>(expr))
            return convert(knownCount(cast->getSubExpr(), depth + 1),
                           cast->getType());
        if (auto *wrapped = dyn_cast<ConstantExpr>(expr))
            return knownCount(wrapped->getSubExpr(), depth + 1);
        if (auto *ref = dyn_cast<DeclRefExpr>(expr))
            if (auto *variable = dyn_cast<VarDecl>(ref->getDecl())) {
                if (unstable.count(variable)
                    || variable->getType().isVolatileQualified())
                    return nullptr;
                if (countGetterAliases.count(variable))
                    return nullptr;
                auto found = aliases.find(variable);
                const Expr *initializer = found == aliases.end()
                                              ? variable->getInit()
                                              : found->second;
                return convert(knownCount(initializer, depth + 1),
                               variable->getType());
            }
        return nullptr;
    }

    void observeGetterCount(const Expr *expr)
    {
        auto value = knownCount(expr);
        if (expr && expr->getType()->isIntegerType())
            getterNeedsLayout |= !portableCount(expr);
        if (value.getAsInteger()) {
            getterCount = std::move(value);
        }
    }
    // Return whether execution is conditional and whether every guard is
    // count>0.
    std::pair<bool, bool> executionGuards(const Stmt *child,
                                          const Expr *count = nullptr)
    {
        bool conditional = false, countOnly = true;
        for (unsigned depth = 0; depth < 100; ++depth) {
            auto parents = ctx.getParents(*child);
            // A call in a local initializer reaches its control flow via
            // VarDecl -> DeclStmt, not directly through statement parents.
            if (parents.size() == 1)
                if (auto *variable = parents[0].get<VarDecl>())
                    parents = ctx.getParents(*variable);
            if (parents.empty())
                break;
            if (parents.size() != 1)
                return { true, false };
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
    void markModified(const Expr *e)
    {
        if (!e)
            return;
        auto name = tableName(e);
        if (!name.empty())
            dynamicTables.insert(name);
        auto getter = getterName(e);
        if (!getter.empty())
            dynamicGetters.insert(getter);
        // A call's arguments are handled independently in VisitCallExpr.
        if (isa<CallExpr>(e))
            return;
        for (auto *child : e->children())
            if (auto *expr = dyn_cast_or_null<Expr>(child))
                markModified(expr);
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
    bool invalidStringReference(const Stmt *stmt)
    {
        if (!stmt)
            return false;
        if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
            if (stringMutations.invalid.count(
                    ref->getDecl()->getCanonicalDecl()))
                return true;
        for (auto *child : stmt->children())
            if (invalidStringReference(child))
                return true;
        return false;
    }
    std::string resolvedStringValue(const Expr *expr)
    {
        return invalidStringReference(expr) ? "" : stringValue(resolve(expr));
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
            if (c->getType()->isPointerType()
                && nativeType(c->getType()->getPointeeType()))
                if (auto *f = c->getDirectCallee())
                    return f->getNameAsString();
        return "";
    }
    void rememberAlias(const ValueDecl *decl, const Expr *value)
    {
        // Snapshot the getter before an output variable is reused.
        auto getter = getterName(value);
        if (!getter.empty())
            getterAliases[decl] = getter;
        else
            getterAliases.erase(decl);
        countGetterAliases.erase(decl);
        aliases[decl] = value;
    }
    static bool losslessCountConversion(ASTContext &ctx, QualType from,
                                        QualType to)
    {
        if (!from->isIntegerType() || !to->isIntegerType())
            return false;
        unsigned a = ctx.getIntWidth(from), b = ctx.getIntWidth(to);
        if (to->isBooleanType())
            return from->isBooleanType();
        // Binding requires 0 <= count <= table length. Signed-to-unsigned
        // conversion at the same width preserves every admissible count.
        return b > a
               || (b == a
                   && (from->isSignedIntegerType()
                       || to->isUnsignedIntegerType()));
    }
    std::string countGetter(const Expr *expr, unsigned depth = 0)
    {
        if (!expr || depth > 40)
            return "";
        if (auto *parens = dyn_cast<ParenExpr>(expr))
            return countGetter(parens->getSubExpr(), depth + 1);
        if (auto *cast = dyn_cast<ImplicitCastExpr>(expr)) {
            auto *sub = cast->getSubExpr();
            return losslessCountConversion(ctx, sub->getType(), cast->getType())
                       ? countGetter(sub, depth + 1)
                       : "";
        }
        if (auto *ref = dyn_cast<DeclRefExpr>(expr)) {
            auto *variable = dyn_cast<VarDecl>(ref->getDecl());
            if (!variable || unstable.count(variable)
                || variable->getType().isVolatileQualified())
                return "";
            if (countGetterAliases.count(variable))
                return countGetterAliases[variable];
            auto it = aliases.find(variable);
            const Expr *value =
                it == aliases.end() ? variable->getInit() : it->second;
            if (!value
                || !losslessCountConversion(ctx, value->getType(),
                                            variable->getType()))
                return "";
            return countGetter(value, depth + 1);
        }
        if (auto *call = dyn_cast<CallExpr>(expr))
            if (auto *function = call->getDirectCallee())
                if (function->getReturnType()->isIntegerType())
                    return function->getNameAsString();
        return "";
    }
    bool positiveCountGuard(const Expr *condition, const Expr *count)
    {
        auto *b = dyn_cast_or_null<BinaryOperator>(strip(condition));
        if (!b || (b->getOpcode() != BO_GT && b->getOpcode() != BO_NE))
            return false;
        auto zero = constant(ctx, b->getRHS()).getAsInteger();
        // reference() also peels negations and narrowing casts. Neither
        // proves that this condition tests the count passed to WAMR.
        auto unchanged = [&](const Expr *value) -> const ValueDecl * {
            while (value) {
                value = value->IgnoreParens();
                if (auto *ref = dyn_cast<DeclRefExpr>(value))
                    return ref->getDecl();
                auto *cast = dyn_cast<CastExpr>(value);
                if (!cast
                    || !losslessCountConversion(
                        ctx, cast->getSubExpr()->getType(), cast->getType()))
                    break;
                value = cast->getSubExpr();
            }
            return nullptr;
        };
        auto *guarded = unchanged(b->getLHS());
        return zero && *zero == 0 && guarded && guarded == unchanged(count);
    }
    // Expand only a full walk over an immutable table, with one getter
    // and registration per index. Arbitrary control flow stays dynamic.
    bool emitModuleLoop(const CallExpr *call, const std::string &function,
                        const Expr *module, const Expr *table,
                        const Expr *count, const std::string &mode)
    {
        auto direct = [](const Expr *expression) -> const ValueDecl * {
            // A cast can truncate the loop index or provider count.
            auto *ref =
                expression
                    ? dyn_cast<DeclRefExpr>(expression->IgnoreParenImpCasts())
                    : nullptr;
            return ref ? ref->getDecl() : nullptr;
        };
        const Stmt *child = call;
        const ForStmt *loop = nullptr;
        for (unsigned depth = 0; depth < 20; ++depth) {
            auto parents = ctx.getParents(*child);
            if (parents.empty() || !parents[0].get<Stmt>())
                return false;
            child = parents[0].get<Stmt>();
            if ((loop = dyn_cast<ForStmt>(child)))
                break;
        }
        if (!loop)
            return false;
        auto *body = dyn_cast<CompoundStmt>(loop->getBody());
        auto *init = dyn_cast_or_null<DeclStmt>(loop->getInit());
        auto *condition =
            dyn_cast_or_null<BinaryOperator>(strip(loop->getCond()));
        auto *increment =
            dyn_cast_or_null<UnaryOperator>(strip(loop->getInc()));
        if (!body || !condition
            || (condition->getOpcode() != BO_LT
                && condition->getOpcode() != BO_NE)
            || !increment || !increment->isIncrementOp())
            return false;
        auto *index = init && init->isSingleDecl()
                          ? dyn_cast<VarDecl>(init->getSingleDecl())
                          : nullptr;
        const Expr *initial = index ? index->getInit() : nullptr;
        if (!index) {
            auto *assignment =
                dyn_cast_or_null<BinaryOperator>(loop->getInit());
            if (!assignment || assignment->getOpcode() != BO_Assign)
                return false;
            index = dyn_cast_or_null<VarDecl>(direct(assignment->getLHS()));
            initial = assignment->getRHS();
        }
        if (!index || !index->isLocalVarDecl() || index->isStaticLocal()
            || !index->getType()->isIntegerType()
            || direct(condition->getLHS()) != index
            || direct(increment->getSubExpr()) != index)
            return false;
        auto zero = constant(ctx, initial).getAsInteger();
        auto bound = constant(ctx, condition->getRHS()).getAsInteger();
        if (!zero || *zero != 0 || !bound || *bound < 1 || *bound > 4096)
            return false;
        if (ctx.getIntWidth(index->getType()) < 32
            || index->getType().isVolatileQualified())
            return false;
        auto *nameLocal = dyn_cast_or_null<VarDecl>(direct(module));
        auto *tableLocal = dyn_cast_or_null<VarDecl>(direct(table));
        auto *countLocal = dyn_cast_or_null<VarDecl>(direct(count));
        for (auto *local : { nameLocal, tableLocal, countLocal })
            if (local
                && (!local->isLocalVarDecl() || local->isStaticLocal()
                    || local->getType().isVolatileQualified()))
                return false;
        auto pointerType = table->IgnoreParenImpCasts()->getType();
        if (!pointerType->isPointerType()
            || !nativeType(pointerType->getPointeeType()))
            return false;
        const Expr *nameValue = nameLocal ? nullptr : module;
        const Expr *countValue = countLocal ? nullptr : count;
        const Expr *tableValue = tableLocal ? nullptr : table;
        unsigned nameWrites = !nameLocal, countWrites = !countLocal,
                 tableWrites = !tableLocal;
        std::vector<const Stmt *> statements(body->body_begin(),
                                             body->body_end());
        if (statements.empty())
            return false;
        for (unsigned n = 0; n + 1 < statements.size(); ++n) {
            auto *stmt = statements[n];
            if (auto *decl = dyn_cast<DeclStmt>(stmt)) {
                for (auto *item : decl->decls()) {
                    auto *variable = dyn_cast<VarDecl>(item);
                    if (!variable || variable->getType().isVolatileQualified())
                        return false;
                    if (variable == nameLocal) {
                        nameValue = variable->getInit();
                        ++nameWrites;
                    }
                    else if (variable == countLocal) {
                        countValue = variable->getInit();
                        countWrites += variable->hasInit();
                    }
                    else if (variable == tableLocal) {
                        if (variable->hasInit()
                            && !variable->getInit()->isNullPointerConstant(
                                ctx, Expr::NPC_ValueDependentIsNotNull)) {
                            tableValue = variable->getInit();
                            ++tableWrites;
                        }
                    }
                    else
                        return false;
                }
            }
            else if (auto *assignment = dyn_cast<BinaryOperator>(stmt)) {
                if (assignment->getOpcode() != BO_Assign)
                    return false;
                if (nameLocal && direct(assignment->getLHS()) == nameLocal) {
                    nameValue = assignment->getRHS();
                    ++nameWrites;
                }
                else if (countLocal
                         && direct(assignment->getLHS()) == countLocal) {
                    countValue = assignment->getRHS();
                    ++countWrites;
                }
                else if (tableLocal
                         && direct(assignment->getLHS()) == tableLocal) {
                    tableValue = assignment->getRHS();
                    ++tableWrites;
                }
                else
                    return false;
            }
            else
                return false;
        }
        if (tableWrites > 1)
            return false;
        if (nameWrites != 1 || countWrites != 1 || !nameValue || !countValue)
            return false;
        auto positive = [&](const Expr *condition) {
            if (!countLocal)
                return false;
            auto *ref = direct(condition);
            if (ref == countLocal)
                return true;
            auto *test = dyn_cast_or_null<BinaryOperator>(strip(condition));
            if (!test
                || (test->getOpcode() != BO_GT && test->getOpcode() != BO_NE)
                || direct(test->getLHS()) != countLocal)
                return false;
            auto zero = constant(ctx, test->getRHS()).getAsInteger();
            return zero && *zero == 0;
        };
        llvm::json::Array failureHelpers;
        const Stmt *last = statements.back();
        auto failureCondition = [&](const Expr *condition) {
            condition = condition->IgnoreParens();
            if (auto *both = dyn_cast<BinaryOperator>(condition);
                both && both->getOpcode() == BO_LAnd) {
                if (!positive(both->getLHS()))
                    return false;
                condition = both->getRHS()->IgnoreParens();
            }
            if (auto *equal = dyn_cast<BinaryOperator>(condition)) {
                auto zero = constant(ctx, equal->getRHS()).getAsInteger();
                return equal->getOpcode() == BO_EQ && zero && *zero == 0
                       && equal->getLHS()->IgnoreParenImpCasts() == call;
            }
            auto *negation = dyn_cast<UnaryOperator>(condition);
            return negation && negation->getOpcode() == UO_LNot
                   && negation->getSubExpr()->IgnoreParenImpCasts() == call;
        };
        if (auto *branch = dyn_cast<IfStmt>(last)) {
            if (branch->getElse() || !failureCondition(branch->getCond()))
                return false;
            const Stmt *failure = branch->getThen();
            std::vector<const Stmt *> exits;
            if (auto *block = dyn_cast<CompoundStmt>(failure))
                exits.assign(block->body_begin(), block->body_end());
            else
                exits.push_back(failure);
            if (exits.empty())
                return false;
            // Failure-only statements may log or clean up, but cannot alter
            // registration inputs, register other providers or reenter the
            // loop.
            std::function<bool(const Stmt *, unsigned)> harmless =
                [&](const Stmt *stmt, unsigned depth) -> bool {
                if (!stmt)
                    return true;
                if (depth > 80
                    || isa<LabelStmt, GotoStmt, IndirectGotoStmt, ContinueStmt>(
                        stmt))
                    return false;
                if (auto *binary = dyn_cast<BinaryOperator>(stmt))
                    if (binary->isAssignmentOp()) {
                        auto *target = direct(binary->getLHS());
                        if (target
                            && (target == index || target == nameLocal
                                || target == tableLocal
                                || target == countLocal))
                            return false;
                    }
                if (auto *unary = dyn_cast<UnaryOperator>(stmt)) {
                    auto *target = direct(unary->getSubExpr());
                    if ((unary->isIncrementDecrementOp()
                         || unary->getOpcode() == UO_AddrOf)
                        && target
                        && (target == index || target == nameLocal
                            || target == tableLocal || target == countLocal))
                        return false;
                }
                if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
                    if (ref->getDecl() == tableLocal)
                        return false;
                if (auto *nested = dyn_cast<CallExpr>(stmt)) {
                    auto *callee = nested->getDirectCallee();
                    if (!callee)
                        return false;
                    failureHelpers.push_back(callee->getNameAsString());
                }
                for (auto *part : stmt->children())
                    if (!harmless(part, depth + 1))
                        return false;
                return true;
            };
            for (unsigned n = 0; n + 1 < exits.size(); ++n)
                if (!harmless(exits[n], 0))
                    return false;
            auto *exit = exits.back();
            if (auto *ret = dyn_cast<ReturnStmt>(exit)) {
                if (!harmless(ret->getRetValue(), 0))
                    return false;
            }
            else if (auto *jump = dyn_cast<GotoStmt>(exit)) {
                // The failure label must be outside the registration loop.
                auto *target = jump->getLabel()->getStmt();
                const Stmt *parent = target;
                bool inside = false;
                for (unsigned d = 0; d < 100 && parent; ++d) {
                    if (parent == loop)
                        inside = true;
                    auto ps = ctx.getParents(*parent);
                    parent = ps.empty() ? nullptr : ps[0].get<Stmt>();
                }
                if (inside
                    || ctx.getSourceManager().isBeforeInTranslationUnit(
                        target->getBeginLoc(), loop->getEndLoc()))
                    return false;
            }
            else if (!isa<BreakStmt>(exit))
                return false;
        }
        else if (last != call)
            return false;
        auto *name =
            dyn_cast_or_null<MemberExpr>(nameValue->IgnoreParenImpCasts());
        auto *getter = dyn_cast<CallExpr>(countValue->IgnoreParenImpCasts());
        auto *member =
            getter ? dyn_cast_or_null<MemberExpr>(strip(getter->getCallee()))
                   : dyn_cast<MemberExpr>(countValue->IgnoreParenImpCasts());
        auto *tableMember =
            tableValue ? dyn_cast<MemberExpr>(tableValue->IgnoreParenImpCasts())
                       : nullptr;
        auto countType = count->IgnoreParenImpCasts()->getType();
        if (!name || !member || !countType->isUnsignedIntegerType()
            || !countValue->IgnoreParenImpCasts()
                    ->getType()
                    ->isUnsignedIntegerType()
            || ctx.getIntWidth(countType) < ctx.getIntWidth(
                   countValue->IgnoreParenImpCasts()->getType()))
            return false;
        if (getter) {
            if (tableWrites || !countLocal || getter->getNumArgs() != 1)
                return false;
            auto *address =
                dyn_cast_or_null<UnaryOperator>(strip(getter->getArg(0)));
            if (!address || address->getOpcode() != UO_AddrOf
                || direct(address->getSubExpr()) != tableLocal)
                return false;
        }
        else if (!tableMember)
            return false;
        auto *names =
            dyn_cast_or_null<ArraySubscriptExpr>(strip(name->getBase()));
        auto *getters =
            dyn_cast_or_null<ArraySubscriptExpr>(strip(member->getBase()));
        auto *tableSubscript = tableMember
                                   ? dyn_cast_or_null<ArraySubscriptExpr>(
                                         strip(tableMember->getBase()))
                                   : nullptr;
        if (!names || !getters || direct(names->getIdx()) != index
            || direct(getters->getIdx()) != index
            || (!getter
                && (!tableSubscript || direct(tableSubscript->getIdx()) != index
                    || reference(tableSubscript->getBase())
                           != reference(names->getBase()))))
            return false;
        auto *array = dyn_cast_or_null<VarDecl>(reference(names->getBase()));
        if (!array || reference(getters->getBase()) != array
            || !array->hasGlobalStorage())
            return false;
        auto *type = ctx.getAsConstantArrayType(array->getType());
        auto *record =
            type ? type->getElementType()->getAs<RecordType>() : nullptr;
        auto *values = dyn_cast_or_null<InitListExpr>(strip(array->getInit()));
        if (!type || !record || !type->getElementType().isConstQualified()
            || type->getSize().getLimitedValue() != (uint64_t)*bound || !values)
            return false;
        if (values->isSyntacticForm() && values->getSemanticForm())
            values = values->getSemanticForm();
        if (values->getNumInits() != (uint64_t)*bound)
            return false;
        int nameIndex = -1, getterIndex = -1, tableIndex = -1, fieldIndex = 0;
        for (auto *field : record->getDecl()->fields()) {
            if (field == name->getMemberDecl())
                nameIndex = fieldIndex;
            if (field == member->getMemberDecl())
                getterIndex = fieldIndex;
            if (tableMember && field == tableMember->getMemberDecl())
                tableIndex = fieldIndex;
            ++fieldIndex;
        }
        if (nameIndex < 0 || getterIndex < 0 || (!getter && tableIndex < 0))
            return false;
        struct Entry {
            std::string module, getter, table;
            llvm::json::Value count;
        };
        std::vector<Entry> entries;
        for (auto *value : values->inits()) {
            auto *row = dyn_cast_or_null<InitListExpr>(strip(value));
            if (!row
                || row->getNumInits()
                       <= (unsigned)std::max(nameIndex, getterIndex))
                return false;
            auto moduleName = stringValue(row->getInit(nameIndex));
            if (moduleName.empty())
                return false;
            if (getter) {
                auto *fn = dyn_cast_or_null<FunctionDecl>(
                    reference(row->getInit(getterIndex)));
                if (!fn)
                    return false;
                entries.push_back(
                    { moduleName, fn->getNameAsString(), "", nullptr });
            }
            else {
                if (row->getNumInits() <= (unsigned)tableIndex)
                    return false;
                auto tableNameValue = tableName(row->getInit(tableIndex));
                auto countValue = constant(ctx, row->getInit(getterIndex));
                if (tableNameValue.empty() || !countValue.getAsInteger()
                    || !portableCount(row->getInit(getterIndex)))
                    return false;
                entries.push_back(
                    { moduleName, "", tableNameValue, std::move(countValue) });
            }
        }
        auto guards = executionGuards(loop);
        bool needsLayout =
            !portableCount(initial) || !portableCount(condition->getRHS());
        for (auto &entry : entries)
            calls.push_back(llvm::json::Object{
                { "caller", caller ? caller->getNameAsString() : "" },
                { "function", function },
                { "module", entry.module },
                { "failure_helpers", llvm::json::Array(failureHelpers) },
                { "table", entry.table.empty()
                               ? llvm::json::Value(nullptr)
                               : llvm::json::Value(entry.table) },
                { "count", std::move(entry.count) },
                { "count_getter", entry.getter.empty()
                                      ? llvm::json::Value(nullptr)
                                      : llvm::json::Value(entry.getter) },
                { "mode", mode },
                { "getter", entry.getter.empty()
                                ? llvm::json::Value(nullptr)
                                : llvm::json::Value(entry.getter) },
                { "location", location(ctx, call->getExprLoc()) },
                { "conditional", guards.first },
                { "count_guard", guards.second },
                { "count_needs_layout", needsLayout },
                { "unresolved", false } });
        return true;
    }
    // Require a single unconditional call, with all three original parameters
    // in their original positions. A matching prototype alone proves nothing.
    bool forwardsRegistration(const CallExpr *call)
    {
        if (!caller || caller->getNumParams() != 3 || call->getNumArgs() != 3)
            return false;
        auto *body = dyn_cast_or_null<CompoundStmt>(caller->getBody());
        if (!body || body->size() != 1)
            return false;
        const Stmt *stmt = body->body_front();
        if (auto *ret = dyn_cast<ReturnStmt>(stmt))
            stmt = ret->getRetValue();
        auto *expr = dyn_cast_or_null<Expr>(stmt);
        if (!expr)
            return false;
        expr = expr->IgnoreParenImpCasts();
        if (auto *discard = dyn_cast<CStyleCastExpr>(expr))
            if (discard->getType()->isVoidType())
                expr = discard->getSubExpr()->IgnoreParenImpCasts();
        if (expr != call)
            return false;
        for (unsigned i = 0; i < 3; ++i) {
            auto *arg = call->getArg(i);
            auto *ref = dyn_cast<DeclRefExpr>(arg->IgnoreParenImpCasts());
            if (!ref || ref->getDecl() != caller->getParamDecl(i))
                return false;
            auto argumentType = arg->getType(), parameterType = ref->getType();
            if (argumentType->isPointerType()
                && parameterType->isPointerType()) {
                argumentType = argumentType->getPointeeType();
                parameterType = parameterType->getPointeeType();
            }
            if (!ctx.hasSameUnqualifiedType(argumentType, parameterType))
                return false;
        }
        return true;
    }

    // The public full-init call supplies the initializer. The runner's plugin
    // loader receives its table at runtime. Recognize the exact member triples
    // from one object, independent of the checkout directory.
    bool indirectRegistration(const CallExpr *call)
    {
        if (!caller || call->getNumArgs() != 3)
            return false;
        auto name = caller->getNameAsString();
        bool init = name == "wasm_runtime_full_init_internal";
        if (!init && name != "load_native_lib")
            return false;
        const char *fields[] = { init ? "native_module_name" : "module_name",
                                 "native_symbols", "n_native_symbols" };
        const ValueDecl *base = nullptr;
        for (unsigned i = 0; i < 3; ++i) {
            auto *m =
                dyn_cast<MemberExpr>(call->getArg(i)->IgnoreParenImpCasts());
            if (!m || m->getMemberDecl()->getName() != fields[i])
                return false;
            auto *ref =
                dyn_cast<DeclRefExpr>(m->getBase()->IgnoreParenImpCasts());
            if (!ref || (base && ref->getDecl() != base))
                return false;
            base = ref->getDecl();
        }
        if (!base || !base->getType()->isPointerType())
            return false;
        if (!init)
            return base->getType()->getPointeeType().getAsString()
                   == "struct native_lib";
        return caller->getNumParams() == 1 && caller->getParamDecl(0) == base
               && !initFields.count(base) && !unstable.count(base);
    }

    // Follow only direct addresses and unchanged aliases of a complete
    // initializer object. A runtime pointer parameter has no known storage.
    const ValueDecl *addressedRecord(const Expr *expr, unsigned depth = 0)
    {
        if (!expr || depth > 12)
            return nullptr;
        expr = strip(expr);
        if (auto *address = dyn_cast<UnaryOperator>(expr)) {
            if (address->getOpcode() != UO_AddrOf)
                return nullptr;
            auto *ref = dyn_cast<DeclRefExpr>(strip(address->getSubExpr()));
            if (ref && ref->getType()->isRecordType())
                return ref->getDecl();
        }
        if (auto *ref = dyn_cast<DeclRefExpr>(expr)) {
            auto it = aliases.find(ref->getDecl());
            if (it != aliases.end() && !unstable.count(ref->getDecl())
                && !ref->getType().isVolatileQualified())
                return addressedRecord(it->second, depth + 1);
        }
        return nullptr;
    }

    void emitCall(const CallExpr *c, const std::string &function,
                  const Expr *module, const Expr *table, const Expr *count,
                  const std::string &mode, bool initUnknown = false)
    {
        if (!initUnknown
            && emitModuleLoop(c, function, module, table, count, mode))
            return;
        std::string tn = tableName(table), gn = getterName(table);
        llvm::json::Object item{
            { "caller", caller ? caller->getNameAsString() : "" },
            { "function", function },
            { "module", nullptr },
            { "table", nullptr },
            { "count", knownCount(count) },
            { "count_getter", countGetter(count) },
            { "mode", mode },
            { "getter", nullptr },
            { "location", location(ctx, c->getExprLoc()) }
        };
        auto [conditional, countGuard] = executionGuards(c, count);
        item["conditional"] = conditional;
        item["count_guard"] = countGuard;
        if (item["count"].getAsInteger() && !portableCount(count))
            item["count_needs_layout"] = true;
        item["unresolved"] = initUnknown || referencesUnstable(module)
                             || referencesUnstable(table)
                             || referencesUnstable(count);
        std::string mn = resolvedStringValue(module);
        if (!mn.empty())
            item["module"] = mn;
        if (!tn.empty())
            item["table"] = tn;
        if (!gn.empty())
            item["getter"] = gn;
        calls.push_back(std::move(item));
    }

    bool getterBodySafe(const FunctionDecl *function)
    {
        auto *body = dyn_cast_or_null<CompoundStmt>(function->getBody());
        if (!body)
            return false;
        unsigned returns = 0;
        unsigned tableOutputs = 0, countOutputs = 0, moduleOutputs = 0;
        const ReturnStmt *lastReturn = nullptr;
        bool safe = true;
        std::function<void(const Stmt *)> inspect = [&](const Stmt *statement) {
            if (!statement || !safe)
                return;
            if (auto *ret = dyn_cast<ReturnStmt>(statement)) {
                ++returns;
                lastReturn = ret;
                if (auto *value = ret->getRetValue()) {
                    if (value->getType()->isIntegerType())
                        ++countOutputs;
                    else if (value->getType()->isPointerType()
                             && nativeType(value->getType()->getPointeeType()))
                        ++tableOutputs;
                }
            }
            if (isa<GotoStmt, IndirectGotoStmt, LabelStmt>(statement))
                safe = false;
            if (auto *ref = dyn_cast<DeclRefExpr>(statement)) {
                auto *parameter = dyn_cast<ParmVarDecl>(ref->getDecl());
                if (parameter && parameter->getType()->isPointerType()) {
                    const Stmt *use = ref;
                    auto parent = [&]() -> const Stmt * {
                        auto parents = ctx.getParents(*use);
                        return parents.empty() ? nullptr
                                               : parents[0].get<Stmt>();
                    };
                    const Stmt *next = parent();
                    while (next && isa<ImplicitCastExpr, ParenExpr>(next)) {
                        use = next;
                        next = parent();
                    }
                    auto *deref = dyn_cast_or_null<UnaryOperator>(next);
                    if (!deref || deref->getOpcode() != UO_Deref) {
                        safe = false;
                        return;
                    }
                    use = deref;
                    auto *assignment =
                        dyn_cast_or_null<BinaryOperator>(parent());
                    if (!assignment || assignment->getOpcode() != BO_Assign
                        || strip(assignment->getLHS()) != deref) {
                        safe = false;
                        return;
                    }
                    QualType output = parameter->getType()->getPointeeType();
                    const Expr *value = assignment->getRHS();
                    if (output->isPointerType()
                        && nativeType(output->getPointeeType()))
                        safe = ++tableOutputs == 1 && !tableName(value).empty();
                    else if (output->isIntegerType())
                        safe = ++countOutputs == 1
                               && knownCount(value).getAsInteger().has_value();
                    else if (output->isPointerType()
                             && output->getPointeeType()->isCharType())
                        safe = ++moduleOutputs == 1
                               && !resolvedStringValue(value).empty();
                    else
                        safe = false;
                }
            }
            for (auto *child : statement->children())
                inspect(child);
        };
        inspect(body);
        return safe && tableOutputs == 1 && countOutputs <= 1 && returns <= 1
               && (returns ? body->body_back() == lastReturn
                           : function->getReturnType()->isVoidType());
    }

  public:
    void prepareStrings(TranslationUnitDecl *decl)
    {
        stringMutations.TraverseDecl(decl);
        stringMutations.finish();
    }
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
        getterNeedsLayout = false;
        getterTable.clear();
        getterModule.clear();
        getterCount = nullptr;
        bool ok = RecursiveASTVisitor::TraverseFunctionDecl(f);
        if (!getterTable.empty() && f->hasBody()) {
            llvm::json::Object g{
                { "function", f->getNameAsString() },
                { "table", getterTable },
                { "count", std::move(getterCount) },
                { "module", getterModule.empty()
                                ? llvm::json::Value(nullptr)
                                : llvm::json::Value(getterModule) },
                { "internal", f->getFormalLinkage() == Linkage::Internal },
                { "location", location(ctx, f->getLocation()) }
            };
            g["unresolved"] = getterDynamic || !getterBodySafe(f);
            if (getterNeedsLayout)
                g["count_needs_layout"] = true;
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
        auto key = f->getNameAsString();
        if (!funcs.count(key) || f->isThisDeclarationADefinition()
            || (!f->hasBody()
                && (f->hasAttr<WebAssemblyImportModuleAttr>()
                    || f->hasAttr<WebAssemblyImportNameAttr>())))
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
            rememberAlias(v, v->getInit());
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
        if (a->getElementType().isVolatileQualified())
            dynamicTables.insert(v->getNameAsString());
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
                                     { "signature_state", "unresolved" },
                                     { "location",
                                       e ? location(ctx, e->getExprLoc())
                                         : location(ctx, v->getLocation()) } };
            if (row && row->getNumInits() >= 3) {
                auto name = stringValue(row->getInit(0));
                if (!name.empty())
                    item["name"] = name;
                auto *f =
                    dyn_cast_or_null<FunctionDecl>(reference(row->getInit(1)));
                if (f)
                    item["function"] = f->getNameAsString();
                else
                    item["reason"] = "function pointer is not a statically "
                                     "resolved declaration";
                const Expr *signature = strip(row->getInit(2));
                if (auto *literal = stringLiteral(signature)) {
                    auto text = literal->getString().split('\0').first.str();
                    item["signature"] = text;
                    item["signature_state"] =
                        text.empty() ? "empty" : "present";
                }
                else if (signature->isNullPointerConstant(
                             ctx, Expr::NPC_ValueDependentIsNotNull)) {
                    item["signature_state"] = "null";
                }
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
        markModified(lhs);
        if (lhs->getType()->isRecordType()) {
            auto *base = reference(lhs);
            if (auto *op = dyn_cast<UnaryOperator>(lhs))
                if (op->getOpcode() == UO_Deref)
                    base = addressedRecord(op->getSubExpr());
            if (base) {
                initFields.erase(base);
                zeroInitialized.erase(base);
                unstable.insert(base);
            }
        }
        if (auto *d = dyn_cast_or_null<DeclRefExpr>(lhs)) {
            if (executionGuards(b).first || referencesUnstable(b->getRHS()))
                unstable.insert(d->getDecl());
            rememberAlias(d->getDecl(), b->getRHS());
        }
        if (auto *m = dyn_cast_or_null<MemberExpr>(lhs)) {
            auto *base = reference(m->getBase());
            if (m->isArrow())
                if (auto *object = addressedRecord(m->getBase()))
                    base = object;
            if (base) {
                auto field = m->getMemberDecl()->getNameAsString();
                initFields[base][field] = b->getRHS();
                if ((field == "native_symbols" || field == "n_native_symbols"
                     || field == "native_module_name")
                    && (b->getOpcode() != BO_Assign || executionGuards(b).first
                        || referencesUnstable(b->getRHS())))
                    unstable.insert(base);
            }
        }
        if (auto *u = dyn_cast_or_null<UnaryOperator>(lhs))
            if (u->getOpcode() == UO_Deref && caller) {
                if (isa_and_nonnull<ParmVarDecl>(reference(u->getSubExpr()))) {
                    std::string t = tableName(b->getRHS());
                    if (!t.empty())
                        getterTable = t;
                    auto m = resolvedStringValue(b->getRHS());
                    if (!m.empty())
                        getterModule = m;
                    observeGetterCount(b->getRHS());
                }
            }
        return true;
    }
    bool VisitUnaryOperator(UnaryOperator *u)
    {
        if (u->isIncrementDecrementOp()) {
            if (auto *v = reference(u->getSubExpr()))
                unstable.insert(v);
            markModified(u->getSubExpr());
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
        observeGetterCount(r->getRetValue());
        return true;
    }
    bool VisitDeclRefExpr(DeclRefExpr *ref)
    {
        auto *function = dyn_cast<FunctionDecl>(ref->getDecl());
        if (!function || function->hasBody())
            return true;
        auto *module = function->getAttr<WebAssemblyImportModuleAttr>();
        auto *field = function->getAttr<WebAssemblyImportNameAttr>();
        if ((!module && !field) || unevaluated(ctx, ref))
            return true;
        const Expr *value = ref;
        bool direct = false;
        for (unsigned depth = 0; depth < 12; ++depth) {
            auto parents = ctx.getParents(*value);
            if (parents.size() != 1)
                break;
            if (auto *paren = parents[0].get<ParenExpr>())
                value = paren;
            else if (auto *cast = parents[0].get<ImplicitCastExpr>()) {
                if (cast->getCastKind() != CK_FunctionToPointerDecay)
                    break;
                value = cast;
            }
            else {
                auto *call = parents[0].get<CallExpr>();
                direct = call && call->getCallee() == value
                         && call->getDirectCallee() == function;
                break;
            }
        }
        importUses.push_back(llvm::json::Object{
            { "module", module ? module->getImportModule().str() : "env" },
            { "field", field ? field->getImportName().str()
                             : function->getNameAsString() },
            { "caller", caller ? caller->getNameAsString() : "" },
            { "direct", direct },
            { "location", location(ctx, ref->getLocation()) } });
        return true;
    }
    bool VisitCallExpr(CallExpr *c)
    {
        if (unevaluated(ctx, c))
            return true;
        auto *f = c->getDirectCallee();
        std::string name = f ? f->getNameAsString() : "<indirect>";
        if (caller)
            functionCalls[caller->getNameAsString()].insert(name);
        bool fullInit = name == "wasm_runtime_full_init";
        bool registration = name == "wasm_runtime_register_natives"
                            || name == "wasm_native_register_natives"
                            || name == "wasm_runtime_register_natives_raw"
                            || name == "wasm_native_register_natives_raw"
                            || fullInit;
        if (registration && !fullInit) {
            if (forwardsRegistration(c)) {
                forwarders[caller->getNameAsString()] =
                    name.find("_raw") == std::string::npos ? "normal" : "raw";
                return true;
            }
            if (indirectRegistration(c))
                return true;
        }
        // A definition in another translation unit can establish whether
        // this is a forwarder. Preserve the call site and its source order.
        bool candidate =
            !registration && c->getNumArgs() == 3
            && (!f || f->getNumParams() == 3)
            && c->getArg(0)->getType()->isPointerType()
            && c->getArg(1)->getType()->isPointerType()
            && nativeType(c->getArg(1)->getType()->getPointeeType())
            && c->getArg(2)->getType()->isIntegerType();
        if (candidate && f && forwardsRegistration(c)) {
            forwarderTargets[caller->getNameAsString()] = name;
            return true;
        }
        bool getter = f && f->getReturnType()->isPointerType()
                      && nativeType(f->getReturnType()->getPointeeType());
        if (f)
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
            if (getter && variable && variable->getType()->isIntegerType()) {
                countGetterAliases[variable] = name;
                continue;
            }
            if (getter && variable && variable->getType()->isPointerType()
                && nativeType(variable->getType()->getPointeeType())) {
                getterAliases[variable] = name;
                continue;
            }
            if (registration
                || (f && candidate && i == 1
                    && (!tableName(c->getArg(i)).empty()
                        || !getterName(c->getArg(i)).empty())))
                continue;
            markModified(c->getArg(i));
            if (!variable)
                variable = addressedRecord(c->getArg(i));
            if (getter || !variable)
                continue;
            bool zeroInit = false;
            if ((name == "memset" || name == "__builtin_memset") && i == 0
                && c->getNumArgs() == 3 && !executionGuards(c).first) {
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
                zeroInitialized.insert(variable);
                unstable.erase(variable);
            }
            else
                unstable.insert(variable);
        }
        if (candidate)
            emitCall(c, name, c->getArg(0), c->getArg(1), c->getArg(2),
                     "candidate");
        if (registration && !fullInit && c->getNumArgs() >= 3)
            emitCall(c, name, c->getArg(0), c->getArg(1), c->getArg(2),
                     name.find("_raw") != std::string::npos ? "raw" : "normal");
        if (fullInit && c->getNumArgs()) {
            auto *v = addressedRecord(c->getArg(0));
            if (!v || unstable.count(v) || v->getType().isVolatileQualified()) {
                emitCall(c, name, nullptr, nullptr, nullptr, "normal", true);
            }
            else {
                auto &fields = initFields[v];
                if (fields.count("n_native_symbols"))
                    emitCall(c, name, fields["native_module_name"],
                             fields["native_symbols"],
                             fields["n_native_symbols"], "normal");
                else if (!zeroInitialized.count(v))
                    emitCall(c, name, nullptr, nullptr, nullptr, "normal",
                             true);
            }
        }
        return true;
    }
    void finish(unsigned defaultRegParm)
    {
        llvm::json::Array fs, rs;
        for (auto [name, f] : funcs) {
            auto fact = functionFact(ctx, f);
            // On i386 regparm changes the argument locations without
            // changing Clang's CC_C classification. The attribute overrides
            // the translation-unit default, including explicit regparm(0).
            if (ctx.getTargetInfo().getTriple().getArch()
                == llvm::Triple::x86) {
                auto *type = f->getType()->getAs<FunctionType>();
                if (type->getHasRegParm() ? type->getRegParmType()
                                          : defaultRegParm)
                    fact["calling_convention"] = "unsupported";
            }
            llvm::json::Array callees;
            for (const auto &callee : functionCalls[name])
                callees.push_back(callee);
            fact["called_functions"] = std::move(callees);
            if (forwarders.count(name))
                fact["registration_forwarder"] = forwarders[name];
            if (forwarderTargets.count(name))
                fact["registration_forwarder_target"] = forwarderTargets[name];
            fact["memory_evidence"] = memoryFacts(ctx, f);
            fs.push_back(std::move(fact));
        }
        std::vector<const RecordDecl *> sorted(records.begin(), records.end());
        std::sort(sorted.begin(), sorted.end(), [&](auto *a, auto *b) {
            return recordId(ctx, a) < recordId(ctx, b);
        });
        for (auto *r : sorted)
            rs.push_back(recordFact(ctx, r));
        out["target"] = ctx.getTargetInfo().getTriple().str();
        out["endian"] = ctx.getTargetInfo().isBigEndian() ? "big" : "little";
        llvm::json::Array dynamic;
        for (auto &name : dynamicTables)
            if (externalTables.count(name))
                dynamic.push_back(name);
        out["dynamic_tables"] = std::move(dynamic);
        llvm::json::Array escaped;
        for (const auto &name : dynamicGetters)
            escaped.push_back(name);
        out["dynamic_getters"] = std::move(escaped);
        for (auto &table : tables)
            if (auto name = table.getAsObject()->getString("name"))
                if (dynamicTables.count(name->str())) {
                    (*table.getAsObject())["dynamic"] = true;
                    (*table.getAsObject())["reason"] =
                        "table storage is modified or passed to an unanalyzed "
                        "function";
                }
        out["import_uses"] = std::move(importUses);
        out["functions"] = std::move(fs);
        out["records"] = std::move(rs);
        out["tables"] = std::move(tables);
        out["registration_calls"] = std::move(calls);
        out["getters"] = std::move(getters);
    }
};
class Consumer : public ASTConsumer
{
    llvm::json::Object &out;
    Preprocessor &preprocessor;
    unsigned defaultRegParm;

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
    explicit Consumer(llvm::json::Object &o, CompilerInstance &compiler)
      : out(o)
      , preprocessor(compiler.getPreprocessor())
      , defaultRegParm(compiler.getCodeGenOpts().NumRegisterParameters)
    {
    }
    void HandleTranslationUnit(ASTContext &ctx) override
    {
        if (ctx.getLangOpts().CPlusPlus) {
            auto id = ctx.getDiagnostics().getCustomDiagID(
                DiagnosticsEngine::Error,
                "the API checker accepts C sources only");
            ctx.getDiagnostics().Report(id);
            return;
        }
        FactsVisitor visitor(ctx, out);
        if (!ctx.getTargetInfo().getTriple().isWasm())
            visitor.prepareStrings(ctx.getTranslationUnitDecl());
        visitor.TraverseDecl(ctx.getTranslationUnitDecl());
        if (!ctx.getDiagnostics().hasErrorOccurred()) {
            visitor.finish(defaultRegParm);
            llvm::json::Object features;
            for (auto name :
                 { "WASM_ENABLE_REF_TYPES", "WASM_ENABLE_GC",
                   "WASM_ENABLE_STRINGREF", "WASM_ENABLE_MEMORY64",
                   "WAMR_BUILD_REF_TYPES", "WAMR_BUILD_GC",
                   "WAMR_BUILD_STRINGREF", "WAMR_BUILD_MEMORY64" }) {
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
        return std::make_unique<Consumer>(out, compiler);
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
