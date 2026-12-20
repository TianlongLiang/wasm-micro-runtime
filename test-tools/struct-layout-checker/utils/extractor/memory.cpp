/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include "clang/AST/Attr.h"
#include "clang/AST/ParentMapContext.h"
#include "clang/Basic/SourceManager.h"
#include <functional>

using namespace clang;
namespace wamr {
namespace {
// Body observations describe memory representation. They do not establish
// runtime bounds or prove that a validation dominates every memory access.
class MemoryFacts : public EvaluatedVisitor<MemoryFacts>
{
    const FunctionDecl *function;
    std::map<const ValueDecl *, const Expr *> aliases;
    std::map<const ValueDecl *, std::vector<const Expr *>> assignments;
    std::set<const ValueDecl *> modified;
    std::set<const ValueDecl *> escapedOrIncremented;
    llvm::json::Array observations;
    std::map<const ParmVarDecl *, unsigned> handleUses;
    std::set<const ParmVarDecl *> convertedOrDiscarded;
    std::vector<const Expr *> returned;
    std::vector<const CallExpr *> helperCalls;
    std::vector<const CallExpr *> copyCalls;
    bool convertedReturn = false;
    SourceLocation lostType;
    std::set<const DeclRefExpr *> handleReferences;
    std::set<const DeclRefExpr *> pointerValueUses;
    std::vector<const CallExpr *> offsetCalls;
    std::vector<const MemberExpr *> changedMembers;
    std::vector<const CastExpr *> pointerCasts;
    std::map<const ParmVarDecl *, std::vector<const CastExpr *>>
        typedConversions;
    std::map<const ValueDecl *, std::vector<const DeclRefExpr *>> references;
    std::map<const ParmVarDecl *, std::set<const DeclRefExpr *>> recordUses;
    std::map<const ParmVarDecl *, std::set<const VarDecl *>> castAliases;
    std::set<const ParmVarDecl *> indirectRecordCasts;
    std::map<const ParmVarDecl *, std::vector<const CallExpr *>> rawRecordCalls;

    std::map<std::pair<const FunctionDecl *, unsigned>, bool> addressConsumers;
    unsigned variadicSlots = 0;
    bool recoversAddress = false;

    bool supportedPointee(QualType q)
    {
        return q->isRecordType() || q->isIntegerType() || q->isFloatingType();
    }
    bool erased(QualType q)
    {
        if (!q->isPointerType())
            return false;
        auto p = q->getPointeeType();
        return p->isVoidType() || (p->isCharType() && ctx.getTypeSize(p) == 8);
    }

    bool samePointer(QualType a, QualType b)
    {
        return a->isPointerType() && b->isPointerType()
               && ctx.hasSameUnqualifiedType(a->getPointeeType(),
                                             b->getPointeeType());
    }
    // Clang exposes both the syntactic and semantic initializer forms.
    bool sameInitializer(const DynTypedNodeList &parents)
    {
        const InitListExpr *list = nullptr;
        for (const auto &parent : parents) {
            const Stmt *node = parent.get<Stmt>();
            while (node && isa<DesignatedInitExpr>(node)) {
                auto above = ctx.getParents(*node);
                if (above.size() != 1)
                    return false;
                node = above[0].get<Stmt>();
            }
            auto *form = dyn_cast_or_null<InitListExpr>(node);
            if (!form)
                return false;
            auto *semantic =
                form->isSemanticForm() ? form : form->getSemanticForm();
            if (!semantic || (list && list != semantic))
                return false;
            list = semantic;
        }
        return list != nullptr;
    }
    static bool scansArguments(const FunctionDecl *callee)
    {
        for (auto *attr : callee->specific_attrs<FormatAttr>())
            if (attr->getType()->getName() == "scanf"
                || attr->getType()->getName() == "gnu_scanf")
                return true;
        auto name = callee->getName();
        name.consume_front("__isoc99_");
        name.consume_front("__isoc23_");
        name.consume_back("_s");
        name.consume_front("v");
        return name == "scanf" || name == "fscanf" || name == "sscanf"
               || name == "wscanf" || name == "fwscanf" || name == "swscanf";
    }

    bool forwardsVariadicList(const FunctionDecl *callee)
    {
        if (!callee->hasBody())
            return false;
        const VarDecl *list = nullptr;
        bool started = false, forwarded = false, ended = false;
        for (auto *stmt : callee->getBody()->children()) {
            if (auto *decl = dyn_cast_or_null<DeclStmt>(stmt)) {
                if (!decl->isSingleDecl() || list)
                    return false;
                list = dyn_cast<VarDecl>(decl->getSingleDecl());
                if (!list || list->hasInit()
                    || !ctx.hasSameUnqualifiedType(list->getType(),
                                                   ctx.getBuiltinVaListType()))
                    return false;
                continue;
            }
            auto *call = dyn_cast_or_null<CallExpr>(stmt);
            auto *fn = call ? call->getDirectCallee() : nullptr;
            if (!fn || !list || ended || scansArguments(fn))
                return false;
            auto name = fn->getNameAsString();
            if (name == "__builtin_va_start" || name == "__builtin_va_end") {
                if (reference(call->getArg(0)) != list)
                    return false;
                if (name == "__builtin_va_start")
                    started = true;
                else
                    ended = true;
                continue;
            }
            if (!started)
                return false;
            bool passed = false;
            for (auto *arg : call->arguments()) {
                auto *ref = dyn_cast<DeclRefExpr>(arg->IgnoreParenImpCasts());
                if (!ref
                    || (ref->getDecl() != list
                        && !isa<ParmVarDecl>(ref->getDecl())))
                    return false;
                passed |= ref->getDecl() == list;
            }
            if (!passed || forwarded)
                return false;
            forwarded = true;
        }
        return started && forwarded && ended;
    }

    // Follow integer values only to decide whether a visible body can turn
    // them back into addresses. This is a may-use analysis, not a layout proof.
    bool consumesAddress(
        const FunctionDecl *callee, unsigned slot,
        std::set<std::pair<const FunctionDecl *, unsigned>> &active)
    {
        if (!callee || !callee->hasBody())
            return false;
        callee = callee->getDefinition();
        auto key = std::make_pair(callee, slot);
        if (auto found = addressConsumers.find(key);
            found != addressConsumers.end())
            return found->second;
        if (active.size() >= 64 || !active.insert(key).second)
            return true;
        std::vector<const Stmt *> nodes, pending{ callee->getBody() };
        std::map<const ValueDecl *, std::vector<const Expr *>> values;
        std::map<const VAArgExpr *, unsigned> slots;
        unsigned next = callee->getNumParams();
        bool ambiguous = false;
        unsigned starts = 0;
        while (!pending.empty()) {
            auto *node = evaluatedPart(ctx, pending.back());
            pending.pop_back();
            if (!node)
                continue;
            nodes.push_back(node);
            if (auto *call = dyn_cast<CallExpr>(node))
                if (auto *fn = call->getDirectCallee()) {
                    auto name = fn->getNameAsString();
                    if (name == "__builtin_va_copy"
                        || (name == "__builtin_va_start" && ++starts > 1))
                        ambiguous = true;
                }
            if (auto *va = dyn_cast<VAArgExpr>(node)) {
                slots[va] = next++;
                auto cursor = DynTypedNode::create(*va);
                while (!cursor.get<FunctionDecl>()) {
                    auto parents = ctx.getParents(cursor);
                    if (parents.size() != 1) {
                        ambiguous = true;
                        break;
                    }
                    cursor = parents[0];
                    auto *stmt = cursor.get<Stmt>();
                    if (stmt) {
                        auto *op = dyn_cast<BinaryOperator>(stmt);
                        if (isa<IfStmt, ForStmt, WhileStmt, DoStmt, SwitchStmt,
                                ConditionalOperator>(stmt)
                            || (op && op->isLogicalOp()))
                            ambiguous = true;
                    }
                }
            }
            if (auto *decl = dyn_cast<DeclStmt>(node))
                for (auto *item : decl->decls())
                    if (auto *var = dyn_cast<VarDecl>(item))
                        if (var->hasInit())
                            values[var].push_back(var->getInit());
            if (auto *op = dyn_cast<BinaryOperator>(node))
                if (op->isAssignmentOp()) {
                    auto *lhs = strip(op->getLHS());
                    if (auto *ref = dyn_cast<DeclRefExpr>(lhs))
                        values[ref->getDecl()].push_back(op->getRHS());
                    if (auto *member = dyn_cast<MemberExpr>(lhs))
                        values[member->getMemberDecl()].push_back(op->getRHS());
                }
            std::vector<const Stmt *> children;
            for (auto *child : node->children())
                children.push_back(child);
            pending.insert(pending.end(), children.rbegin(), children.rend());
        }
        std::set<const ValueDecl *> visiting;
        std::function<bool(const Expr *)> depends = [&](const Expr *expr) {
            expr = dyn_cast_or_null<Expr>(evaluatedPart(ctx, expr));
            if (!expr)
                return false;
            expr = expr->IgnoreParens();
            if (auto *va = dyn_cast<VAArgExpr>(expr))
                return slot >= callee->getNumParams()
                       && (ambiguous || slots[va] == slot);
            const ValueDecl *decl = nullptr;
            if (auto *ref = dyn_cast<DeclRefExpr>(expr))
                decl = ref->getDecl();
            if (auto *member = dyn_cast<MemberExpr>(expr)) {
                if (depends(member->getBase()))
                    return true;
                decl = member->getMemberDecl();
            }
            if (decl) {
                if (slot < callee->getNumParams()
                    && decl == callee->getParamDecl(slot))
                    return true;
                if (!visiting.insert(decl).second)
                    return false;
                bool result = false;
                for (auto *value : values[decl])
                    if (depends(value)) {
                        result = true;
                        break;
                    }
                visiting.erase(decl);
                return result;
            }
            for (auto *child : expr->children())
                if (auto *value = dyn_cast_or_null<Expr>(child))
                    if (depends(value))
                        return true;
            return false;
        };
        bool result = false;
        for (auto *node : nodes) {
            if (auto *va = dyn_cast<VAArgExpr>(node))
                if (va->getType()->isPointerType() && depends(va))
                    result = true;
            if (auto *cast = dyn_cast<CastExpr>(node))
                if (cast->getCastKind() == CK_IntegralToPointer
                    && depends(cast->getSubExpr()))
                    result = true;
            if (auto *nested = dyn_cast<CallExpr>(node))
                for (unsigned i = 0; i < nested->getNumArgs(); ++i)
                    if (depends(nested->getArg(i))
                        && consumesAddress(nested->getDirectCallee(), i,
                                           active))
                        result = true;
            if (result)
                break;
        }
        active.erase(key);
        addressConsumers[key] = result;
        return result;
    }

    bool consumesAddress(const FunctionDecl *callee, unsigned slot)
    {
        std::set<std::pair<const FunctionDecl *, unsigned>> active;
        return consumesAddress(callee, slot, active);
    }

    void integerAddressSources(const Expr *expr,
                               std::set<const ValueDecl *> &seen,
                               std::set<const ParmVarDecl *> &sources,
                               bool address = true)
    {
        if (!expr)
            return;
        expr = dyn_cast_or_null<Expr>(evaluatedPart(ctx, strip(expr)));
        if (!expr)
            return;
        const ValueDecl *decl = nullptr;
        if (auto *ref = dyn_cast<DeclRefExpr>(expr))
            decl = ref->getDecl();
        if (auto *member = dyn_cast<MemberExpr>(expr))
            decl = member->getMemberDecl();
        if (decl) {
            if (!seen.insert(decl).second)
                return;
            if (auto *param = dyn_cast<ParmVarDecl>(decl))
                if (address
                    && (param->getType()->isPointerType()
                        || param->getType()->isIntegerType()))
                    sources.insert(param);
            for (auto *value : assignments[decl])
                integerAddressSources(value, seen, sources, address);
            if (auto *record = decl->getType()->getAs<RecordType>())
                for (auto *field : record->getDecl()->fields())
                    if (seen.insert(field).second)
                        for (auto *value : assignments[field])
                            integerAddressSources(value, seen, sources);
        }
        else if (auto *op = dyn_cast<UnaryOperator>(expr)) {
            if (op->getOpcode() == UO_AddrOf
                && op->getSubExpr()->getType()->isRecordType())
                integerAddressSources(op->getSubExpr(), seen, sources, false);
        }
        else if (isa<BinaryOperator>(expr) || isa<ConditionalOperator>(expr)
                 || isa<InitListExpr>(expr))
            for (auto *child : expr->children())
                if (auto *value = dyn_cast_or_null<Expr>(child))
                    integerAddressSources(value, seen, sources);
    }

    bool variadicValue(const CallExpr *call, const Expr *value)
    {
        auto *callee = call->getDirectCallee();
        if (!callee || !callee->isVariadic())
            return false;
        unsigned argument = call->getNumArgs();
        for (unsigned i = callee->getNumParams(); i < call->getNumArgs(); ++i)
            if (call->getArg(i) == value)
                argument = i;
        if (argument == call->getNumArgs())
            return false;
        if (!value->getType()->isPointerType())
            return !consumesAddress(callee, argument);
        if (scansArguments(callee))
            return false;
        // A visible va_arg operation proves that the body consumes the
        // argument. A literal format cannot override that evidence.
        if (callee->hasBody()) {
            std::vector<const Stmt *> pending{ callee->getBody() };
            while (!pending.empty()) {
                auto *stmt = pending.back();
                pending.pop_back();
                if (!stmt)
                    continue;
                if (isa<VAArgExpr>(stmt))
                    return false;
                if (auto *nested = dyn_cast<CallExpr>(stmt))
                    if (auto *fn = nested->getDirectCallee())
                        if (scansArguments(fn))
                            return false;
                for (auto *child : stmt->children())
                    pending.push_back(child);
            }
        }
        bool formatted = false;
        for (auto *attr : callee->specific_attrs<FormatAttr>())
            formatted |= attr->getType()->getName() == "printf"
                         || attr->getType()->getName() == "gnu_printf";
        // Deferred logging can prepend type tags to its va_list. Its visible
        // body must forward that list intact to a direct call.
        if (forwardsVariadicList(callee))
            return true;
        for (unsigned f = 0; f < callee->getNumParams(); ++f) {
            auto *literal =
                dyn_cast_or_null<StringLiteral>(strip(call->getArg(f)));
            if (!literal || literal->getCharByteWidth() != 1)
                continue;
            auto format = literal->getString().split('\0').first;
            unsigned slot = callee->getNumParams();
            for (size_t i = 0; i < format.size(); ++i) {
                if (format[i] != '%')
                    continue;
                if (++i == format.size())
                    return false;
                if (format[i] == '%')
                    continue;
                while (i < format.size()
                       && llvm::StringRef("-+ #0.123456789hljztL*")
                              .contains(format[i])) {
                    if (format[i] == '*')
                        ++slot;
                    ++i;
                }
                if (i == format.size())
                    return false;
                if (slot++ == argument)
                    return format[i] == 'p';
            }
            if (!formatted)
                return false;
        }
        return formatted;
    }
    // Follow the converted value to each consumer, including every local alias.
    // A type-preserving null test is harmless but supplies no pointee evidence.
    bool retainedUse(const Expr *value, QualType pointer, bool &consumed,
                     unsigned depth = 0)
    {
        lostType = value->getExprLoc();
        if (depth > 24)
            return false;
        auto parents = ctx.getParents(*value);
        if (parents.size() != 1 && !sameInitializer(parents))
            return false;
        const auto &parent = parents[0];
        if (auto *paren = parent.get<ParenExpr>())
            return retainedUse(paren, pointer, consumed, depth + 1);
        if (auto *cast = parent.get<CastExpr>()) {
            if (cast->getCastKind() == CK_PointerToBoolean)
                return true;
            if (cast->getType()->isVoidPointerType()
                || cast->getCastKind() == CK_PointerToIntegral) {
                const Expr *converted = cast;
                auto above = ctx.getParents(*converted);
                while (above.size() == 1) {
                    auto *outer = above[0].get<Expr>();
                    if (!outer
                        || !(isa<ParenExpr>(outer)
                             || (isa<CastExpr>(outer)
                                 && outer->getType()->isIntegerType())))
                        break;
                    converted = outer;
                    above = ctx.getParents(*converted);
                }
                auto *call =
                    above.size() == 1 ? above[0].get<CallExpr>() : nullptr;
                auto *callee = call ? call->getDirectCallee() : nullptr;
                if (!callee)
                    return false;
                if (variadicValue(call, converted))
                    return true;
                bool copy = std::find(copyCalls.begin(), copyCalls.end(), call)
                            != copyCalls.end();
                if (copy) {
                    for (unsigned i = 0; i < 2; ++i)
                        if (call->getArg(i) == converted) {
                            auto other = copyElement(
                                call->getArg(1 - i)->IgnoreParenImpCasts());
                            if (!other.isNull()
                                && (other->isVoidType() || other->isCharType()
                                    || ctx.hasSameUnqualifiedType(
                                        pointer->getPointeeType(), other))) {
                                consumed = true;
                                return true;
                            }
                        }
                }
                if (isByteClear(call) && call->getArg(0) == cast) {
                    consumed = true;
                    return true;
                }
                return false;
            }
            return samePointer(pointer, cast->getType())
                   && retainedUse(cast, pointer, consumed, depth + 1);
        }
        if (auto *local = parent.get<VarDecl>()) {
            if (!local->isLocalVarDecl() || local->isStaticLocal()
                || modified.count(local)
                || !samePointer(pointer, local->getType())
                || local->getType().isVolatileQualified()
                || references[local].empty())
                return false;
            for (auto *ref : references[local])
                if (!retainedUse(ref, pointer, consumed, depth + 1))
                    return false;
            return true;
        }
        // Neither an unevaluated sizeof nor taking the address of a
        // dereference proves a typed access to the original bytes.
        auto typedUse = [&](const Expr *use) {
            const Stmt *cursor = use;
            while (cursor) {
                auto above = ctx.getParents(*cursor);
                if (above.size() != 1 && !sameInitializer(above))
                    return false;
                cursor = above[0].get<Stmt>();
                if (!cursor)
                    break;
                if (isa<UnaryExprOrTypeTraitExpr>(cursor))
                    return true;
                if (auto *op = dyn_cast<UnaryOperator>(cursor))
                    if (op->getOpcode() == UO_AddrOf
                        && samePointer(pointer, op->getType()))
                        return false;
            }
            consumed = true;
            return true;
        };
        if (auto *member = parent.get<MemberExpr>())
            return member->getBase() == value && typedUse(member);
        if (auto *subscript = parent.get<ArraySubscriptExpr>())
            return subscript->getBase() == value && typedUse(subscript);
        if (auto *unary = parent.get<UnaryOperator>()) {
            if (unary->getOpcode() == UO_Deref)
                return typedUse(unary);
            return unary->getOpcode() == UO_LNot;
        }
        if (auto *binary = parent.get<BinaryOperator>()) {
            if (binary->getOpcode() == BO_Assign && binary->getRHS() == value) {
                auto *lhs = dyn_cast<DeclRefExpr>(strip(binary->getLHS()));
                auto *local = lhs ? dyn_cast<VarDecl>(lhs->getDecl()) : nullptr;
                auto above = ctx.getParents(*binary);
                if (!local || !local->hasLocalStorage() || local->hasInit()
                    || modified.count(local)
                    || escapedOrIncremented.count(local)
                    || assignments[local].size() != 1
                    || !samePointer(pointer, local->getType())
                    || local->getType().isVolatileQualified()
                    || above.size() != 1
                    || above[0].get<Stmt>() != function->getBody())
                    return false;
                for (auto *ref : references[local]) {
                    if (ref == lhs)
                        continue;
                    if (ctx.getSourceManager().isBeforeInTranslationUnit(
                            ref->getBeginLoc(), binary->getBeginLoc())) {
                        const Stmt *cursor = ref;
                        bool unevaluated = false;
                        while (cursor) {
                            auto parents = ctx.getParents(*cursor);
                            if (parents.size() != 1)
                                break;
                            cursor = parents[0].get<Stmt>();
                            if (cursor
                                && isa<UnaryExprOrTypeTraitExpr>(cursor)) {
                                unevaluated = true;
                                break;
                            }
                        }
                        if (!unevaluated)
                            return false;
                        continue;
                    }
                    if (!retainedUse(ref, pointer, consumed, depth + 1))
                        return false;
                }
                return true;
            }
            if (binary->getOpcode() == BO_EQ || binary->getOpcode() == BO_NE) {
                auto *other = binary->getLHS() == value ? binary->getRHS()
                                                        : binary->getLHS();
                return other->isNullPointerConstant(
                    ctx, Expr::NPC_ValueDependentIsNotNull);
            }
            if ((binary->getOpcode() == BO_Add || binary->getOpcode() == BO_Sub)
                && samePointer(pointer, binary->getType()))
                return retainedUse(binary, pointer, consumed, depth + 1);
            return false;
        }
        if (auto *call = parent.get<CallExpr>()) {
            if (variadicValue(call, value))
                return true;
            auto *callee = call->getDirectCallee();
            if (!callee)
                return false;
            for (unsigned i = 0; i < call->getNumArgs(); ++i)
                if (call->getArg(i) == value) {
                    if (i >= callee->getNumParams()
                        || !samePointer(pointer,
                                        callee->getParamDecl(i)->getType()))
                        return false;
                    return typedUse(call);
                }
            return false;
        }
        if (parent.get<ReturnStmt>()
            && samePointer(pointer, function->getReturnType())) {
            consumed = true;
            return true;
        }
        return false;
    }

    // Preserve all 32 offset bits through casts and unchanged local aliases.
    // strip()/resolve() deliberately discard casts and cannot prove this.
    const Expr *offsetSource(const Expr *expr, unsigned depth = 0)
    {
        if (!expr || depth > 24 || !expr->getType()->isIntegerType()
            || ctx.getIntWidth(expr->getType()) < 32)
            return nullptr;
        expr = expr->IgnoreParens();
        if (auto *cast = dyn_cast<CastExpr>(expr))
            return offsetSource(cast->getSubExpr(), depth + 1);
        if (isa<MemberExpr>(expr))
            return expr;
        auto *ref = dyn_cast<DeclRefExpr>(expr);
        if (!ref || modified.count(ref->getDecl())
            || escapedOrIncremented.count(ref->getDecl())
            || ref->getType().isVolatileQualified())
            return nullptr;
        if (auto *p = dyn_cast<ParmVarDecl>(ref->getDecl()))
            return ctx.getIntWidth(p->getType()) == 32 && !assignments.count(p)
                       ? ref
                       : nullptr;
        auto *local = dyn_cast<VarDecl>(ref->getDecl());
        auto it = aliases.find(ref->getDecl());
        if (!local || !local->hasLocalStorage() || it == aliases.end()
            || !ctx.getSourceManager().isBeforeInTranslationUnit(
                it->second->getEndLoc(), ref->getBeginLoc()))
            return nullptr;
        if (!local->hasInit()) {
            // Do not infer a value from a conditional or deferred write.
            auto parents = ctx.getParents(*it->second);
            if (parents.size() != 1 || !parents[0].get<BinaryOperator>())
                return nullptr;
            auto outer = ctx.getParents(*parents[0].get<BinaryOperator>());
            if (outer.size() != 1
                || outer[0].get<Stmt>() != function->getBody())
                return nullptr;
        }
        return offsetSource(it->second, depth + 1);
    }

    void observeOffsetField(const Expr *expr, const char *use)
    {
        // Keep the complete path back to the wrapper parameter. Two
        // parameters can share a type without sharing conversion evidence.
        std::string path;
        const RecordDecl *record = nullptr;
        while (auto *member = dyn_cast_or_null<MemberExpr>(expr)) {
            auto *field = dyn_cast<FieldDecl>(member->getMemberDecl());
            if (!field)
                break;
            if (!field->getName().empty())
                path =
                    field->getNameAsString() + (path.empty() ? "" : "." + path);
            record = field->getParent();
            expr = resolve(member->getBase());
        }
        if (auto *op = dyn_cast_or_null<UnaryOperator>(expr))
            if (op->getOpcode() == UO_Deref)
                expr = resolve(op->getSubExpr());
        auto *param = directParameter(expr);
        if (record && param && param->getFunctionScopeIndex() > 0
            && !assignments.count(param)) {
            observations.push_back(llvm::json::Object{
                { "record", recordId(ctx, record) },
                { "offset_param", (int64_t)param->getFunctionScopeIndex() - 1 },
                { "offset_field", path },
                { "offset_use", use } });
        }
    }

    // Also find parameters behind unsupported arithmetic or narrowing, so a
    // second, valid conversion cannot conceal an unexplained conversion.
    std::set<const ParmVarDecl *> offsetSources(const Expr *argument,
                                                const Expr *source,
                                                bool validation)
    {
        std::set<const ParmVarDecl *> sources;
        std::set<const Stmt *> seen;
        std::vector<const Stmt *> pending{ argument };
        while (!pending.empty()) {
            auto *stmt = evaluatedPart(ctx, pending.back());
            pending.pop_back();
            if (!stmt || !seen.insert(stmt).second)
                continue;
            if (auto *member = dyn_cast<MemberExpr>(stmt)) {
                if (member->getType()->isIntegerType())
                    observeOffsetField(member, validation ? "validation"
                                               : source == member
                                                   ? "conversion"
                                                   : "incomplete");
            }
            if (auto *ref = dyn_cast<DeclRefExpr>(stmt)) {
                if (auto *p = dyn_cast<ParmVarDecl>(ref->getDecl()))
                    sources.insert(p);
                auto it = assignments.find(ref->getDecl());
                if (it != assignments.end())
                    pending.insert(pending.end(), it->second.begin(),
                                   it->second.end());
            }
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        return sources;
    }

    bool retainedOffset(const CallExpr *call, QualType &pointer)
    {
        const Expr *value = call;
        for (unsigned depth = 0; depth < 24; ++depth) {
            auto parents = ctx.getParents(*value);
            if (parents.size() != 1)
                return false;
            if (auto *paren = parents[0].get<ParenExpr>()) {
                value = paren;
                continue;
            }
            auto *cast = parents[0].get<CastExpr>();
            if (!cast || !cast->getType()->isPointerType())
                return false;
            auto pointee = cast->getType()->getPointeeType();
            if (pointee->isVoidType()) {
                value = cast;
                continue;
            }
            if (!supportedPointee(pointee))
                return false;
            pointer = cast->getType();
            bool consumed = false;
            return retainedUse(cast, pointer, consumed) && consumed;
        }
        return false;
    }

    // Count syntax nodes only once. A cast in a null test must not also
    // account for an unrelated read through a different pointer type.
    void allowRecordUse(const Expr *e)
    {
        auto *ref = dyn_cast<DeclRefExpr>(e->IgnoreParenImpCasts());
        if (ref)
            if (auto *p = dyn_cast<ParmVarDecl>(ref->getDecl()))
                if (erased(p->getType()))
                    recordUses[p].insert(ref);
    }

    const Expr *resolve(const Expr *e, unsigned depth = 0)
    {
        e = strip(e);
        if (depth < 12)
            if (auto *d = dyn_cast_or_null<DeclRefExpr>(e)) {
                auto it = aliases.find(d->getDecl());
                if (it != aliases.end() && !modified.count(d->getDecl()))
                    return resolve(it->second, depth + 1);
            }
        return e;
    }
    const ParmVarDecl *parameter(const Expr *e)
    {
        auto *d = dyn_cast_or_null<DeclRefExpr>(resolve(e));
        return d ? dyn_cast<ParmVarDecl>(d->getDecl()) : nullptr;
    }
    const ParmVarDecl *directParameter(const Expr *e)
    {
        auto *d = dyn_cast_or_null<DeclRefExpr>(strip(e));
        return d ? dyn_cast<ParmVarDecl>(d->getDecl()) : nullptr;
    }
    const ParmVarDecl *helperArgument(const Expr *e, unsigned depth = 0)
    {
        if (!e || depth > 12)
            return nullptr;
        e = e->IgnoreParens();
        if (auto *cast = dyn_cast<CastExpr>(e)) {
            auto from = cast->getSubExpr()->getType();
            auto to = cast->getType();
            if (from->isVoidType() || to->isVoidType() || from->isBitIntType()
                || to->isBitIntType()
                || !(from->isIntegerType() || from->isPointerType())
                || from->isPointerType() != to->isPointerType()
                || ctx.getTypeSize(from) > ctx.getTypeSize(to))
                return nullptr;
            return helperArgument(cast->getSubExpr(), depth + 1);
        }
        auto *ref = dyn_cast<DeclRefExpr>(e);
        if (!ref || modified.count(ref->getDecl()))
            return nullptr;
        auto alias = aliases.find(ref->getDecl());
        if (alias != aliases.end())
            return helperArgument(alias->second, depth + 1);
        return dyn_cast<ParmVarDecl>(ref->getDecl());
    }
    void noteHandle(const Expr *expr)
    {
        if (auto *p = directParameter(expr)) {
            ++handleUses[p];
            if (auto *ref = dyn_cast<DeclRefExpr>(strip(expr)))
                handleReferences.insert(ref);
        }
    }
    void add(const ParmVarDecl *p, llvm::json::Object value)
    {
        if (!p)
            return;
        // A helper need not take an execution environment. Keep cast
        // evidence for its first argument at slot -1, which is excluded
        // when the same function is bound as a wrapper.
        if (p->getFunctionScopeIndex() == 0) {
            auto kind = value.getString("kind");
            if (kind != "record_cast" && kind != "unresolved_cast"
                && kind != "typed_reinterpretation")
                return;
        }
        value["param"] = (int64_t)p->getFunctionScopeIndex() - 1;
        observations.push_back(std::move(value));
    }
    bool carriesLayout(QualType type)
    {
        return !type.isNull()
               && (type->isRecordType()
                   || (supportedPointee(type) && !type->isIncompleteType()
                       && ctx.getTypeSize(type) > ctx.getCharWidth()));
    }

    QualType copyElement(const Expr *value)
    {
        auto type = value->getType();
        if (auto *array = ctx.getAsArrayType(type))
            return array->getElementType();
        if (type->isPointerType()) {
            auto pointee = type->getPointeeType();
            if (auto *array = ctx.getAsArrayType(pointee))
                return array->getElementType();
            return pointee;
        }
        return QualType();
    }

    // Match portable element counts without relying on the discovery ABI.
    std::pair<bool, bool> copyArrayExtent(const Expr *peer, const Expr *extent,
                                          QualType observed)
    {
        auto type = peer->IgnoreParenImpCasts()->getType();
        if (type->isPointerType() && type->getPointeeType()->isArrayType())
            type = type->getPointeeType();
        auto *array = ctx.getAsConstantArrayType(type);
        if (!array)
            return { false, false };
        if (auto *size = dyn_cast<UnaryExprOrTypeTraitExpr>(extent))
            return { size->getKind() == UETT_SizeOf
                         && ctx.hasSameUnqualifiedType(
                             size->getTypeOfArgument(), type),
                     false };
        auto *mul = dyn_cast<BinaryOperator>(extent);
        if (!mul || mul->getOpcode() != BO_Mul)
            return { false, false };
        for (bool reverse : { false, true }) {
            auto *term = reverse ? mul->getLHS() : mul->getRHS();
            auto *count = reverse ? mul->getRHS() : mul->getLHS();
            auto *size =
                dyn_cast<UnaryExprOrTypeTraitExpr>(term->IgnoreParenImpCasts());
            if (!size || size->getKind() != UETT_SizeOf
                || !ctx.hasSameUnqualifiedType(size->getTypeOfArgument(),
                                               observed))
                continue;
            auto n = constant(ctx, count).getAsInteger();
            if (n)
                return {
                    *n >= 0 && (uint64_t)*n == array->getSize().getZExtValue(),
                    *n < 0 || (uint64_t)*n > array->getSize().getZExtValue()
                };
        }
        return { false, false };
    }

    bool checkedCopyLength(const CallExpr *call, const ParmVarDecl *length,
                           QualType observed)
    {
        auto *body = dyn_cast<CompoundStmt>(function->getBody());
        if (!body)
            return false;
        std::vector<const Stmt *> pendingLabels{ body };
        while (!pendingLabels.empty()) {
            auto *stmt = pendingLabels.back();
            pendingLabels.pop_back();
            if (!stmt)
                continue;
            if (isa<GotoStmt>(stmt) || isa<IndirectGotoStmt>(stmt)
                || isa<LabelStmt>(stmt))
                return false;
            for (auto *child : stmt->children())
                pendingLabels.push_back(child);
        }
        for (auto *stmt : body->body()) {
            if (!ctx.getSourceManager().isBeforeInTranslationUnit(
                    stmt->getBeginLoc(), call->getBeginLoc()))
                break;
            auto *guard = dyn_cast<IfStmt>(stmt);
            if (!guard || guard->getElse()
                || !ctx.getSourceManager().isBeforeInTranslationUnit(
                    guard->getEndLoc(), call->getBeginLoc()))
                continue;
            auto *failure = guard->getThen();
            if (auto *block = dyn_cast<CompoundStmt>(failure))
                failure = block->size() == 1 ? *block->body_begin() : nullptr;
            if (!failure || !isa<ReturnStmt>(failure))
                continue;
            std::vector<const Expr *> pending{ guard->getCond() };
            while (!pending.empty()) {
                auto *expr = pending.back()->IgnoreParenImpCasts();
                pending.pop_back();
                auto *op = dyn_cast<BinaryOperator>(expr);
                if (!op)
                    continue;
                if (op->getOpcode() == BO_LOr) {
                    pending.push_back(op->getLHS());
                    pending.push_back(op->getRHS());
                    continue;
                }
                if (op->getOpcode() != BO_NE)
                    continue;
                for (bool reverse : { false, true }) {
                    auto *value = reverse ? op->getLHS() : op->getRHS();
                    auto *size = dyn_cast<UnaryExprOrTypeTraitExpr>(
                        value->IgnoreParenImpCasts());
                    auto *operand = reverse ? op->getRHS() : op->getLHS();
                    if (size && size->getKind() == UETT_SizeOf
                        && ctx.hasSameUnqualifiedType(size->getTypeOfArgument(),
                                                      observed)
                        && helperArgument(operand) == length)
                        return true;
                }
            }
        }
        return false;
    }

    const ParmVarDecl *memberOrigin(const Expr *value, bool member = false,
                                    unsigned depth = 0)
    {
        if (!value || depth > 24)
            return nullptr;
        value = resolve(value);
        if (auto *field = dyn_cast_or_null<MemberExpr>(value))
            return memberOrigin(field->getBase(), true, depth + 1);
        if (auto *sub = dyn_cast_or_null<ArraySubscriptExpr>(value))
            return memberOrigin(sub->getBase(), member, depth + 1);
        if (auto *op = dyn_cast_or_null<UnaryOperator>(value)) {
            if (op->getOpcode() == UO_AddrOf || op->getOpcode() == UO_Deref)
                return memberOrigin(op->getSubExpr(), member, depth + 1);
        }
        if (auto *op = dyn_cast_or_null<BinaryOperator>(value)) {
            if (op->isAdditiveOp() && op->getType()->isPointerType()) {
                auto *base = op->getLHS()->getType()->isPointerType()
                                 ? op->getLHS()
                                 : op->getRHS();
                return memberOrigin(base, member, depth + 1);
            }
        }
        return member ? parameter(value) : nullptr;
    }

    const Expr *roundTripPointer(const CastExpr *cast)
    {
        if (cast->getCastKind() != CK_IntegralToPointer)
            return nullptr;
        const Expr *value = cast->getSubExpr()->IgnoreParens();
        unsigned width = ctx.getTypeSize(cast->getType());
        for (unsigned depth = 0; depth < 12; ++depth) {
            if (!value->getType()->isIntegerType()
                || value->getType()->isBitIntType()
                || ctx.getTypeSize(value->getType()) < width)
                return nullptr;
            auto *conversion = dyn_cast<CastExpr>(value);
            if (!conversion)
                return nullptr;
            value = conversion->getSubExpr()->IgnoreParens();
            if (conversion->getCastKind() == CK_PointerToIntegral)
                return value->getType()->isPointerType()
                               && ctx.getTypeSize(value->getType()) == width
                           ? value
                           : nullptr;
        }
        return nullptr;
    }

    void checkTypedCasts()
    {
        // Follow pointer values, not all variables in the source expression.
        // For instance, a translated address read from a field is a different
        // pointer from the record holding that field.
        std::set<const ParmVarDecl *> changed;
        for (auto *cast : pointerCasts) {
            std::vector<const Expr *> pending{ cast->getSubExpr() };
            std::set<const Expr *> seen;
            while (!pending.empty()) {
                auto *value = strip(pending.back());
                pending.pop_back();
                if (!value || !seen.insert(value).second)
                    continue;
                if (auto *ref = dyn_cast<DeclRefExpr>(value)) {
                    auto *decl = ref->getDecl();
                    if (auto *p = dyn_cast<ParmVarDecl>(decl))
                        if (p->getType()->isPointerType()
                            && !erased(p->getType())
                            && !samePointer(p->getType(), cast->getType()))
                            changed.insert(p);
                    auto it = assignments.find(decl);
                    if (it != assignments.end())
                        pending.insert(pending.end(), it->second.begin(),
                                       it->second.end());
                }
                else if (auto *choice = dyn_cast<ConditionalOperator>(value)) {
                    pending.push_back(choice->getTrueExpr());
                    pending.push_back(choice->getFalseExpr());
                }
                else if (auto *op = dyn_cast<UnaryOperator>(value)) {
                    if (op->getOpcode() != UO_AddrOf)
                        continue;
                    auto *target = strip(op->getSubExpr());
                    if (auto *item = dyn_cast<ArraySubscriptExpr>(target))
                        pending.push_back(item->getBase());
                    else if (auto *deref = dyn_cast<UnaryOperator>(target))
                        if (deref->getOpcode() == UO_Deref)
                            pending.push_back(deref->getSubExpr());
                }
                else if (auto *op = dyn_cast<BinaryOperator>(value)) {
                    if (op->isAdditiveOp()) {
                        pending.push_back(op->getLHS());
                        pending.push_back(op->getRHS());
                    }
                    else if (op->isCommaOp() || op->isAssignmentOp())
                        pending.push_back(op->getRHS());
                }
            }
        }
        for (auto *call : copyCalls) {
            for (unsigned direction = 0; direction < 2; ++direction) {
                auto *source = call->getArg(direction)->IgnoreParenImpCasts();
                auto *p = parameter(source);
                if (p && p->getType()->isPointerType()
                    && (erased(p->getType())
                        || p->getType()->getPointeeType()->isRecordType())) {
                    auto *peer = call->getArg(1 - direction);
                    auto observed = copyElement(peer->IgnoreParenImpCasts());
                    if (observed.isNull() || !carriesLayout(observed))
                        observed = copyElement(resolve(peer));
                    if (!observed.isNull() && carriesLayout(observed)) {
                        // sizeof the same type is portable even if discovery
                        // uses a substitute ABI. Check literal extents against
                        // the actual build measurement in the comparison.
                        auto *extent = call->getArg(2)->IgnoreParenImpCasts();
                        auto *size = dyn_cast<UnaryExprOrTypeTraitExpr>(extent);
                        bool whole = size && size->getKind() == UETT_SizeOf
                                     && ctx.hasSameUnqualifiedType(
                                         size->getTypeOfArgument(), observed);
                        auto arrayExtent =
                            copyArrayExtent(peer, extent, observed);
                        whole |= arrayExtent.first;
                        bool oversized = arrayExtent.second;
                        llvm::json::Object observation{
                            { "kind", "record_cast" },
                            { "copy", true },
                            { "copy_complete", whole },
                            { "copy_invalid_extent", oversized },
                            { "native_type", typeFact(ctx, observed) }
                        };
                        if (auto *length = helperArgument(extent)) {
                            observation["copy_length_param"] =
                                (int64_t)length->getFunctionScopeIndex() - 1;
                            observation["copy_length_checked"] =
                                checkedCopyLength(call, length, observed);
                        }
                        if (isa<IntegerLiteral>(extent))
                            observation["copy_bytes"] =
                                constant(ctx, call->getArg(2));
                        // The declared pointee is already measured. A complete
                        // copy of that exact type adds no second comparison.
                        if (!whole || oversized
                            || !ctx.hasSameUnqualifiedType(
                                p->getType()->getPointeeType(), observed))
                            add(p, std::move(observation));
                    }
                }
                if (auto *member = memberOrigin(source)) {
                    auto from = copyElement(source);
                    auto to = copyElement(
                        call->getArg(1 - direction)->IgnoreParenImpCasts());
                    if (!from.isNull() && !to.isNull() && carriesLayout(from)
                        && carriesLayout(to)
                        && !ctx.hasSameUnqualifiedType(from, to)) {
                        if (!from->isRecordType() || !to->isRecordType())
                            changed.insert(member);
                        else
                            add(member,
                                llvm::json::Object{
                                    { "kind", "member_copy" },
                                    { "source_type", typeFact(ctx, from) },
                                    { "native_type", typeFact(ctx, to) } });
                    }
                }
                if (!p || !p->getType()->isPointerType())
                    continue;
                auto declared = p->getType()->getPointeeType();
                if (!carriesLayout(declared))
                    continue;
                auto *peer = call->getArg(1 - direction);
                for (auto *other :
                     { peer->IgnoreParenImpCasts(), resolve(peer) }) {
                    auto observed = copyElement(other);
                    if (carriesLayout(observed)
                        && !ctx.hasSameUnqualifiedType(declared, observed)
                        && !(declared->isRecordType()
                             && observed->isRecordType()))
                        changed.insert(p);
                }
            }
        }
        for (auto *p : changed)
            add(p, llvm::json::Object{ { "kind", "typed_reinterpretation" } });
    }
    const Expr *lastArg(const CallExpr *call, unsigned fromEnd = 1)
    {
        return call->getNumArgs() >= fromEnd
                   ? call->getArg(call->getNumArgs() - fromEnd)
                   : nullptr;
    }
    QualType sizeType(const Expr *expr)
    {
        auto *size = dyn_cast_or_null<UnaryExprOrTypeTraitExpr>(resolve(expr));
        if (!size || size->getKind() != UETT_SizeOf)
            return {};
        return size->getTypeOfArgument();
    }

    bool offsetResult(const Expr *expr, unsigned depth = 0)
    {
        if (!expr || depth > 20 || !expr->getType()->isIntegerType()
            || ctx.getIntWidth(expr->getType()) < 32)
            return false;
        expr = expr->IgnoreParens();
        if (auto *cast = dyn_cast<CastExpr>(expr))
            return offsetResult(cast->getSubExpr(), depth + 1);
        if (auto *ref = dyn_cast<DeclRefExpr>(expr)) {
            auto values = assignments.find(ref->getDecl());
            if (values != assignments.end()) {
                // calloc initializes an offset to zero and later assigns the
                // allocation result. Every possible value must retain that
                // representation, and escaping storage invalidates the proof.
                auto *variable = dyn_cast<VarDecl>(ref->getDecl());
                if (!variable || !variable->isLocalVarDecl()
                    || !variable->hasInit()
                    || escapedOrIncremented.count(ref->getDecl()))
                    return false;
                bool known = !values->second.empty();
                for (auto *value : values->second)
                    known &= offsetResult(value, depth + 1);
                return known;
            }
        }
        if (auto *branch = dyn_cast<ConditionalOperator>(expr))
            return offsetResult(branch->getTrueExpr(), depth + 1)
                   && offsetResult(branch->getFalseExpr(), depth + 1);
        if (auto *call = dyn_cast<CallExpr>(expr)) {
            auto *callee = call->getDirectCallee();
            if (callee
                && (callee->getNameAsString()
                        == "wasm_runtime_addr_native_to_app"
                    || callee->getNameAsString()
                           == "wasm_runtime_shared_heap_malloc"
                    || callee->getNameAsString()
                           == "wasm_runtime_module_malloc")) {
                convertedReturn = true;
                return true;
            }
        }
        auto zero = constant(ctx, expr).getAsInteger();
        return zero && *zero == 0;
    }

  public:
    MemoryFacts(ASTContext &ctx, const FunctionDecl *function)
      : EvaluatedVisitor(ctx)
      , function(function)
    {
    }
    bool VisitVarDecl(VarDecl *decl)
    {
        if (decl->hasInit()) {
            aliases[decl] = decl->getInit();
            assignments[decl].push_back(decl->getInit());
            auto *init = dyn_cast<InitListExpr>(strip(decl->getInit()));
            auto *record = decl->getType()->getAs<RecordType>();
            if (init && record) {
                if (auto *semantic = init->getSemanticForm())
                    init = semantic;
                unsigned index = 0;
                for (auto *field : record->getDecl()->fields()) {
                    if (index < init->getNumInits())
                        assignments[field].push_back(init->getInit(index));
                    ++index;
                }
            }
        }
        return true;
    }
    bool VisitBinaryOperator(BinaryOperator *op)
    {
        if (op->isLogicalOp()) {
            allowRecordUse(op->getLHS());
            allowRecordUse(op->getRHS());
            noteHandle(op->getLHS());
            noteHandle(op->getRHS());
        }
        if (op->getOpcode() == BO_EQ || op->getOpcode() == BO_NE) {
            for (unsigned reverse = 0; reverse != 2; ++reverse) {
                auto *ptr = reverse ? op->getRHS() : op->getLHS();
                auto *zero = reverse ? op->getLHS() : op->getRHS();
                if (zero->isNullPointerConstant(
                        ctx, Expr::NPC_ValueDependentIsNotNull)) {
                    allowRecordUse(ptr);
                    noteHandle(ptr);
                }
            }
        }
        if (op->isAssignmentOp()) {
            auto *lhs = strip(op->getLHS());
            if (auto *member = dyn_cast<MemberExpr>(lhs)) {
                changedMembers.push_back(member);
                assignments[member->getMemberDecl()].push_back(op->getRHS());
            }
            if (auto *d = dyn_cast<DeclRefExpr>(lhs)) {
                assignments[d->getDecl()].push_back(op->getRHS());
                if (op->getOpcode() != BO_Assign)
                    escapedOrIncremented.insert(d->getDecl());
                // Single assignment temporaries are common for checked sizes.
                // Reassignments cannot reuse an earlier expression as evidence.
                if (aliases.count(d->getDecl()))
                    modified.insert(d->getDecl());
                else
                    aliases[d->getDecl()] = op->getRHS();
            }
        }
        return true;
    }
    bool VisitDeclRefExpr(DeclRefExpr *ref)
    {
        references[ref->getDecl()].push_back(ref);
        return true;
    }
    bool VisitUnaryOperator(UnaryOperator *op)
    {
        if (op->getOpcode() == UO_LNot) {
            allowRecordUse(op->getSubExpr());
            noteHandle(op->getSubExpr());
        }
        if (op->isIncrementDecrementOp() || op->getOpcode() == UO_AddrOf) {
            auto *target = strip(op->getSubExpr());
            if (auto *member = dyn_cast<MemberExpr>(target))
                changedMembers.push_back(member);
            if (auto *d = dyn_cast<DeclRefExpr>(target)) {
                modified.insert(d->getDecl());
                escapedOrIncremented.insert(d->getDecl());
            }
        }
        return true;
    }
    bool VisitIfStmt(IfStmt *branch)
    {
        allowRecordUse(branch->getCond());
        noteHandle(branch->getCond());
        return true;
    }
    bool VisitReturnStmt(ReturnStmt *ret)
    {
        if (ret->getRetValue())
            returned.push_back(ret->getRetValue());
        return true;
    }
    bool VisitVAArgExpr(VAArgExpr *)
    {
        ++variadicSlots;
        return true;
    }
    bool VisitCastExpr(CastExpr *cast)
    {
        recoversAddress |= cast->getCastKind() == CK_IntegralToPointer;
        return true;
    }
    bool VisitCStyleCastExpr(CStyleCastExpr *cast) { return observeCast(cast); }
    bool VisitImplicitCastExpr(ImplicitCastExpr *cast)
    {
        if (erased(cast->getSubExpr()->getType())
            && cast->getType()->isPointerType()
            && supportedPointee(cast->getType()->getPointeeType()))
            return observeCast(cast);
        return true;
    }
    bool observeCast(CastExpr *cast)
    {
        if (cast->getCastKind() == CK_PointerToIntegral)
            if (auto *ref = dyn_cast<DeclRefExpr>(
                    cast->getSubExpr()->IgnoreParenImpCasts())) {
                pointerValueUses.insert(ref);
                allowRecordUse(cast->getSubExpr());
            }
        if (cast->getType()->isPointerType() && !erased(cast->getType())) {
            pointerCasts.push_back(cast);
            const Expr *source = cast->getSubExpr();
            if (auto *roundtrip = roundTripPointer(cast))
                source = roundtrip;
            auto *ref = dyn_cast<DeclRefExpr>(source->IgnoreParenImpCasts());
            auto *p = ref ? dyn_cast<ParmVarDecl>(ref->getDecl()) : nullptr;
            auto *alias = ref ? dyn_cast<VarDecl>(ref->getDecl()) : nullptr;
            auto pointee = cast->getType()->getPointeeType();
            if (!p && supportedPointee(pointee) && alias
                && alias->isLocalVarDecl() && !alias->isStaticLocal()
                && erased(alias->getType()) && alias->hasInit()) {
                auto *base = dyn_cast<DeclRefExpr>(
                    alias->getInit()->IgnoreParenImpCasts());
                if (base && (p = dyn_cast<ParmVarDecl>(base->getDecl()))) {
                    ref = base;
                    castAliases[p].insert(alias);
                }
            }
            if (p && erased(p->getType()) && supportedPointee(pointee)) {
                typedConversions[p].push_back(cast);
                recordUses[p].insert(ref);
            }
            else if (auto *original = parameter(cast->getSubExpr()))
                indirectRecordCasts.insert(original);
        }
        if (cast->getType()->isVoidType()) {
            if (auto *p = directParameter(cast->getSubExpr())) {
                noteHandle(cast->getSubExpr());
                convertedOrDiscarded.insert(p);
            }
        }
        return true;
    }
    bool VisitCallExpr(CallExpr *call)
    {
        auto *callee = call->getDirectCallee();
        if (!callee)
            return true;
        auto name = callee->getNameAsString();
        if ((name == "memcpy" || name == "memmove" || name == "__builtin_memcpy"
             || name == "__builtin_memmove")
            && call->getNumArgs() == 3)
            copyCalls.push_back(call);
        if (name == "wasm_runtime_addr_app_to_native"
            || name == "wasm_runtime_validate_app_addr") {
            offsetCalls.push_back(call);
            return true;
        }
        if (name == "wasm_runtime_addr_native_to_app") {
            if (auto *p = directParameter(lastArg(call))) {
                noteHandle(lastArg(call));
                convertedOrDiscarded.insert(p);
            }
            return true;
        }
        if (name != "wasm_runtime_validate_native_addr") {
            helperCalls.push_back(call);
            return true;
        }
        if (call->getNumArgs() != 3)
            return true;
        allowRecordUse(call->getArg(1));
        noteHandle(call->getArg(1));
        auto *p = parameter(call->getArg(1));
        const Expr *size = resolve(call->getArg(2));
        if (auto *length = parameter(size)) {
            add(p, llvm::json::Object{
                       { "kind", "buffer" },
                       { "length_param",
                         (int64_t)length->getFunctionScopeIndex() - 1 },
                       { "units", "bytes" } });
        }
        if (auto *mul = dyn_cast_or_null<BinaryOperator>(size)) {
            if (mul->getOpcode() == BO_Mul) {
                for (unsigned reverse = 0; reverse != 2; ++reverse) {
                    auto q = sizeType(reverse ? mul->getRHS() : mul->getLHS());
                    auto *count =
                        parameter(reverse ? mul->getLHS() : mul->getRHS());
                    if (!q.isNull() && q->isRecordType() && count)
                        add(p,
                            llvm::json::Object{
                                { "kind", "record_array" },
                                { "count_param",
                                  (int64_t)count->getFunctionScopeIndex() - 1 },
                                { "units", "elements" },
                                { "native", q.getAsString() } });
                }
            }
        }
        return true;
    }

  private:
    void emitOffsets()
    {
        std::map<const ParmVarDecl *, QualType> offsetTypes;
        std::set<const ParmVarDecl *> invalidOffsets;
        if (!offsetCalls.empty())
            for (auto *member : changedMembers)
                observeOffsetField(member, "write");
        for (auto *call : offsetCalls) {
            bool validation = call->getDirectCallee()->getName()
                              == "wasm_runtime_validate_app_addr";
            auto *argument = lastArg(call, validation ? 2 : 1);
            auto *origin = offsetSource(argument);
            auto sources = offsetSources(argument, origin, validation);
            if (validation)
                continue;
            auto *p = directParameter(origin);
            QualType pointer;
            bool valid = p && retainedOffset(call, pointer);
            for (auto *source : sources) {
                if (!valid || source != p) {
                    invalidOffsets.insert(source);
                    continue;
                }
                auto [it, inserted] = offsetTypes.emplace(p, pointer);
                if (!inserted && !samePointer(it->second, pointer))
                    invalidOffsets.insert(p);
            }
        }
        for (auto &[p, pointer] : offsetTypes)
            if (!invalidOffsets.count(p))
                add(p, llvm::json::Object{
                           { "kind", "offset" },
                           { "native_type",
                             typeFact(ctx, pointer->getPointeeType()) } });
    }

    static llvm::json::Object helperIdentity(const CallExpr *call)
    {
        auto *callee = call->getDirectCallee();
        return llvm::json::Object{ { "function", callee->getNameAsString() },
                                   { "internal", callee->getFormalLinkage()
                                                     == Linkage::Internal } };
    }

    void emitHelperCalls()
    {
        // Summarize integer consumers only where a conversion or variadic
        // read can occur. Ordinary relays are followed through address_call.
        unsigned slots = recoversAddress || variadicSlots
                             ? function->getNumParams() + variadicSlots
                             : 0;
        for (unsigned slot = 0; slot < slots; ++slot)
            if (consumesAddress(function, slot))
                observations.push_back(
                    llvm::json::Object{ { "kind", "address_consumption" },
                                        { "param", (int64_t)slot - 1 } });
        for (auto *call : helperCalls) {
            llvm::json::Array arguments;
            bool mapped = false;
            auto *callee = call->getDirectCallee();
            for (unsigned slot = 0; slot < call->getNumArgs(); ++slot) {
                auto *arg = call->getArg(slot);
                bool variadic =
                    callee->isVariadic() && slot >= callee->getNumParams();
                bool valueOnly = variadic && variadicValue(call, arg);
                if (arg->getType()->isIntegerType()
                    || arg->getType()->isRecordType()
                    || (arg->getType()->isPointerType()
                        && arg->getType()->getPointeeType()->isRecordType())) {
                    std::set<const ValueDecl *> seen;
                    std::set<const ParmVarDecl *> sources;
                    integerAddressSources(arg, seen, sources,
                                          arg->getType()->isIntegerType());
                    for (auto *origin : sources) {
                        auto item = helperIdentity(call);
                        item["kind"] = "address_call";
                        item["param"] =
                            (int64_t)origin->getFunctionScopeIndex() - 1;
                        item["slot"] = (int64_t)slot - 1;
                        observations.push_back(std::move(item));
                        if (origin->getType()->isPointerType()
                            && consumesAddress(callee, slot))
                            add(origin,
                                llvm::json::Object{
                                    { "kind", "typed_reinterpretation" } });
                    }
                }
                auto *ref = dyn_cast<DeclRefExpr>(strip(arg));
                auto *direct =
                    ref ? dyn_cast<ParmVarDecl>(ref->getDecl()) : nullptr;
                if (valueOnly && ref) {
                    pointerValueUses.insert(ref);
                    allowRecordUse(ref);
                }
                if (variadic && !valueOnly && direct
                    && direct->getType()->isPointerType()) {
                    pointerValueUses.erase(ref);
                    if (!erased(direct->getType()))
                        add(direct, llvm::json::Object{
                                        { "kind", "typed_reinterpretation" } });
                }
                if (!valueOnly && direct && erased(direct->getType())
                    && (variadic || erased(arg->getType()))) {
                    recordUses[direct].insert(ref);
                    rawRecordCalls[direct].push_back(call);
                }
                // Helpers can pass data in their first argument. Only a
                // bound wrapper reserves that slot for the environment.
                auto *p = helperArgument(arg);
                if (p && !modified.count(p)) {
                    arguments.push_back((int64_t)p->getFunctionScopeIndex()
                                        - 1);
                    mapped = true;
                }
                else
                    arguments.push_back(nullptr);
            }
            if (mapped) {
                auto item = helperIdentity(call);
                item["kind"] = "helper_call";
                item["arguments"] = std::move(arguments);
                observations.push_back(std::move(item));
            }
        }
    }

    llvm::json::Array recordHelpers(const ParmVarDecl *p)
    {
        llvm::json::Array helpers;
        for (auto *call : rawRecordCalls[p]) {
            if (std::find(copyCalls.begin(), copyCalls.end(), call)
                != copyCalls.end())
                continue;
            llvm::json::Array positions;
            for (unsigned i = 0; i < call->getNumArgs(); ++i)
                if (directParameter(call->getArg(i)) == p)
                    positions.push_back((int64_t)i - 1);
            auto helper = helperIdentity(call);
            helper["positions"] = std::move(positions);
            helpers.push_back(std::move(helper));
        }
        return helpers;
    }

    void attachCopyHelpers()
    {
        for (auto &observation : observations) {
            auto *item = observation.getAsObject();
            if (!item || !item->getBoolean("copy").value_or(false))
                continue;
            auto index = item->getInteger("param");
            if (!index)
                continue;
            auto *p = function->getParamDecl(*index + 1);
            (*item)["helpers"] = recordHelpers(p);
            if (modified.count(p)
                || (erased(p->getType())
                    && references[p].size() != recordUses[p].size()))
                (*item)["kind"] = "unresolved_cast";
        }
    }

    void emitTypedConversions()
    {
        for (auto &[p, casts] : typedConversions) {
            auto pointer = casts.front()->getType();
            bool valid = !modified.count(p) && !indirectRecordCasts.count(p)
                         && references[p].size() == recordUses[p].size();
            for (auto *cast : casts) {
                bool consumed = false;
                valid &= samePointer(pointer, cast->getType())
                         && retainedUse(cast, pointer, consumed) && consumed;
            }
            for (auto *alias : castAliases[p])
                valid &= !modified.count(alias) && references[alias].size() == 1
                         && !alias->getType().isVolatileQualified();
            for (auto &[local, init] : aliases) {
                auto *cast = dyn_cast_or_null<CastExpr>(init->IgnoreParens());
                if (cast && directParameter(cast->getSubExpr()) == p
                    && (modified.count(local)
                        || local->getType().isVolatileQualified()))
                    valid = false;
            }
            if (!valid) {
                // Do not let a byte-buffer or string signature hide a
                // conflicting or discarded typed conversion.
                llvm::json::Object item{ { "kind", "unresolved_cast" } };
                bool unique = true;
                for (auto *cast : casts)
                    unique &= samePointer(pointer, cast->getType());
                if (unique && pointer->getPointeeType()->isRecordType()) {
                    item["native_type"] =
                        typeFact(ctx, pointer->getPointeeType());
                    item["access_location"] = location(ctx, lostType);
                }
                add(p, std::move(item));
                continue;
            }
            add(p,
                llvm::json::Object{
                    { "kind", "record_cast" },
                    { "native_type", typeFact(ctx, pointer->getPointeeType()) },
                    { "helpers", recordHelpers(p) } });
        }
    }

    void emitPointerRoles()
    {
        for (auto *p : function->parameters())
            if (p->getType()->isPointerType() && convertedOrDiscarded.count(p)
                && references[p].size() == handleUses[p])
                add(p, llvm::json::Object{ { "kind", "opaque_handle" } });
        // A helper that also reads the bytes cannot justify a caller's
        // independent typed cast solely by checking its bounds.
        for (auto &observation : observations) {
            auto *item = observation.getAsObject();
            if (!item || item->getString("kind") != "buffer")
                continue;
            auto index = item->getInteger("param");
            if (index && *index + 1 < function->getNumParams()) {
                auto *p = function->getParamDecl(*index + 1);
                unsigned remaining = 0;
                for (auto *ref : references[p])
                    remaining += !pointerValueUses.count(ref);
                if (remaining != handleUses[p]) {
                    (*item)["pointee_uses"] = true;
                    for (auto *ref : references[p])
                        if (!handleReferences.count(ref)
                            && !pointerValueUses.count(ref)) {
                            (*item)["access_location"] =
                                location(ctx, ref->getExprLoc());
                            break;
                        }
                }
            }
        }
        for (auto *p : function->parameters())
            if (p->getType()->isPointerType() && references[p].empty()
                && !p->isReferenced())
                add(p, llvm::json::Object{ { "kind", "unused_pointer" } });
    }

    void emitReturnOffset()
    {
        bool resultKnown = !returned.empty();
        for (auto *expr : returned)
            resultKnown &= offsetResult(expr);
        if (resultKnown && convertedReturn)
            observations.push_back(
                llvm::json::Object{ { "kind", "result_offset" } });
    }

  public:
    llvm::json::Array finish()
    {
        if (!function->hasBody())
            return {};
        TraverseStmt(function->getBody());
        checkTypedCasts();
        emitOffsets();
        // The cast proof includes uses in direct helper calls.
        emitHelperCalls();
        attachCopyHelpers();
        emitTypedConversions();
        emitPointerRoles();
        emitReturnOffset();
        return std::move(observations);
    }
};
} // namespace

llvm::json::Array
memoryFacts(ASTContext &ctx, const FunctionDecl *function)
{
    return MemoryFacts(ctx, function).finish();
}
} // namespace wamr
