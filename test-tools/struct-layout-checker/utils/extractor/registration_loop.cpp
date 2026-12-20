/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include <algorithm>
#include "clang/AST/ParentMapContext.h"
#include "clang/Basic/SourceManager.h"

using namespace clang;
namespace wamr {
// A continue inside a switch still targets the surrounding loop.
const Stmt *
transferTarget(ASTContext &ctx, const Stmt *jump)
{
    bool isBreak = isa<BreakStmt>(jump);
    const Stmt *current = jump;
    for (;;) {
        auto parents = ctx.getParents(*current);
        if (parents.size() != 1 || !(current = parents[0].get<Stmt>()))
            return nullptr;
        if (isa<ForStmt, WhileStmt, DoStmt>(current)
            || (isBreak && isa<SwitchStmt>(current)))
            return current;
    }
}

namespace {

// Explicit casts may truncate a count or index. Only ignore implicit casts.
const ValueDecl *
direct(const Expr *expr)
{
    auto *ref =
        expr ? dyn_cast<DeclRefExpr>(expr->IgnoreParenImpCasts()) : nullptr;
    return ref ? ref->getDecl() : nullptr;
}

const ForStmt *
enclosingLoop(ASTContext &ctx, const Stmt *stmt, std::string *rejection)
{
    for (;;) {
        auto parents = ctx.getParents(*stmt);
        if (parents.size() == 1)
            if (auto *var = parents[0].get<VarDecl>())
                parents = ctx.getParents(*var);
        if (parents.size() != 1 || !(stmt = parents[0].get<Stmt>()))
            return nullptr;
        if (auto *loop = dyn_cast<ForStmt>(stmt))
            return loop;
        if (rejection && isa<WhileStmt>(stmt))
            *rejection = location(ctx, stmt->getBeginLoc()) + " WhileStmt";
    }
}

// Require a zero-based, unit-step walk. The array length is checked below.
const VarDecl *
loopIndex(ASTContext &ctx, RegistrationLoop &match)
{
    auto *loop = match.loop;
    auto *condition = dyn_cast_or_null<BinaryOperator>(strip(loop->getCond()));
    auto *increment = dyn_cast_or_null<UnaryOperator>(strip(loop->getInc()));
    if (!condition
        || (condition->getOpcode() != BO_LT && condition->getOpcode() != BO_NE)
        || !increment || !increment->isIncrementOp())
        return nullptr;
    auto *index = dyn_cast_or_null<VarDecl>(direct(condition->getLHS()));
    if (!index || !index->isLocalVarDecl() || index->isStaticLocal()
        || !index->getType()->isIntegerType()
        || index->getType().isVolatileQualified()
        || ctx.getIntWidth(index->getType()) < 32
        || direct(increment->getSubExpr()) != index)
        return nullptr;

    if (auto *decl = dyn_cast_or_null<DeclStmt>(loop->getInit())) {
        if (!decl->isSingleDecl() || decl->getSingleDecl() != index)
            return nullptr;
        match.initial = index->getInit();
    }
    else {
        auto *assign = dyn_cast_or_null<BinaryOperator>(loop->getInit());
        if (!assign || assign->getOpcode() != BO_Assign
            || direct(assign->getLHS()) != index)
            return nullptr;
        match.initial = assign->getRHS();
    }
    match.limit = condition->getRHS();
    auto zero = constant(ctx, match.initial).getAsInteger();
    return zero && *zero == 0 ? index : nullptr;
}

// A count is nonnegative and bounded by the selected table length.
// Widening and same-width signedness conversions preserve that range.
const Expr *
countOperand(ASTContext &ctx, const Expr *value)
{
    unsigned minimum = ~0u;
    value = value->IgnoreParens();
    while (auto *cast = dyn_cast<CastExpr>(value)) {
        auto from = cast->getSubExpr()->getType(), to = cast->getType();
        if (!from->isIntegerType() || !to->isIntegerType())
            return nullptr;
        minimum = std::min(minimum, ctx.getIntWidth(to));
        value = cast->getSubExpr()->IgnoreParens();
    }
    // readRows also checks the getter expression width before binding
    // the local. An intermediate wider local can retain that value.
    return value->getType()->isIntegerType() && minimum >= 32 ? value : nullptr;
}

struct Operand {
    const VarDecl *local;
    const Expr *value;

    explicit Operand(const Expr *argument)
      : local(dyn_cast_or_null<VarDecl>(direct(argument)))
      , value(local ? nullptr : argument)
    {
    }

    bool assign(const Expr *expr)
    {
        if (!expr || value)
            return false;
        value = expr;
        return true;
    }
};

struct Operands {
    Operand module, table, count;
    std::map<const VarDecl *, const Expr *> rows;
    std::vector<const Stmt *> other;
    const Stmt *rejected = nullptr;
    const VarDecl *status = nullptr;
    const CallExpr *registration = nullptr;
    bool skipNull = false;

    bool collect(ASTContext &ctx, const CompoundStmt *body,
                 const VarDecl *index)
    {
        for (auto *local : { module.local, table.local, count.local })
            if (local
                && (!local->isLocalVarDecl() || local->isStaticLocal()
                    || local->getType().isVolatileQualified()))
                return false;

        // Separate operand definitions and row aliases from statements
        // that must independently be shown to preserve those operands.
        for (auto it = body->body_begin(); it != body->body_end() - 1; ++it) {
            if (auto *decl = dyn_cast<DeclStmt>(*it)) {
                for (auto *item : decl->decls()) {
                    auto *var = dyn_cast<VarDecl>(item);
                    if (!var || var->getType().isVolatileQualified())
                        return false;
                    auto *init = var->getInit();
                    if (var == table.local
                        && (!init
                            || init->isNullPointerConstant(
                                ctx, Expr::NPC_ValueDependentIsNotNull)))
                        continue;
                    if (var == status
                        && (!init
                            || init->IgnoreParenImpCasts() == registration))
                        continue;
                    if (var == count.local && !init)
                        continue;
                    if (!assign(var, init)) {
                        auto *row = strip(init);
                        if (auto *addr = dyn_cast_or_null<UnaryOperator>(row))
                            if (addr->getOpcode() == UO_AddrOf)
                                row = strip(addr->getSubExpr());
                        auto *sub = dyn_cast_or_null<ArraySubscriptExpr>(row);
                        if (!sub || direct(sub->getIdx()) != index
                            || !direct(sub->getBase())
                            || init->HasSideEffects(ctx)
                            || !var->isLocalVarDecl() || var->isStaticLocal()) {
                            rejected = *it;
                            return false;
                        }
                        rows[var] = init;
                    }
                }
            }
            else {
                auto *op = dyn_cast<BinaryOperator>(*it);
                if (status && op && op->getOpcode() == BO_Assign
                    && direct(op->getLHS()) == status
                    && op->getRHS()->IgnoreParenImpCasts() == registration)
                    continue;
                if (!op || op->getOpcode() != BO_Assign
                    || !assign(direct(op->getLHS()), op->getRHS()))
                    other.push_back(*it);
            }
        }
        return module.value && count.value;
    }

    bool assign(const ValueDecl *target, const Expr *expr)
    {
        if (target)
            for (auto *operand : { &module, &count, &table })
                if (operand->local == target)
                    return operand->assign(expr);
        return false;
    }

    bool skipsEmpty(ASTContext &ctx, const Stmt *stmt) const
    {
        auto *branch = dyn_cast<IfStmt>(stmt);
        if (!branch || branch->getElse() || !count.local
            || !ctx.getSourceManager().isBeforeInTranslationUnit(
                count.value->getEndLoc(), branch->getBeginLoc()))
            return false;
        auto *skip = branch->getThen();
        if (auto *block = dyn_cast<CompoundStmt>(skip)) {
            if (block->size() != 1)
                return false;
            skip = block->body_front();
        }
        if (!isa<ContinueStmt>(skip))
            return false;
        auto *cond = branch->getCond()->IgnoreParens();
        if (auto *negation = dyn_cast<UnaryOperator>(cond))
            return negation->getOpcode() == UO_LNot
                   && direct(negation->getSubExpr()) == count.local;
        auto *op = dyn_cast<BinaryOperator>(cond);
        return op && op->getOpcode() == BO_EQ
               && direct(op->getLHS()) == count.local
               && op->getRHS()->isIntegerConstantExpr(ctx)
               && constant(ctx, op->getRHS()).getAsInteger() == 0;
    }

    bool positiveCount(ASTContext &ctx, const Expr *condition) const
    {
        if (!count.local)
            return false;
        if (direct(condition) == count.local)
            return true;
        auto *test = dyn_cast_or_null<BinaryOperator>(strip(condition));
        if (!test || (test->getOpcode() != BO_GT && test->getOpcode() != BO_NE)
            || direct(test->getLHS()) != count.local)
            return false;
        auto zero = constant(ctx, test->getRHS()).getAsInteger();
        return zero && *zero == 0;
    }
};

// A failure path may log or clean up but must leave the loop without
// changing registration inputs. Python checks the named helpers across files.
struct FailurePath {
    ASTContext &ctx;
    RegistrationLoop &match;
    const VarDecl *index;
    const Operands &inputs;

    bool protectedTarget(const Expr *expr) const
    {
        std::vector<const Stmt *> pending{ expr };
        while (!pending.empty()) {
            auto *stmt = pending.back();
            pending.pop_back();
            if (!stmt)
                continue;
            if (auto *ref = dyn_cast<DeclRefExpr>(stmt)) {
                auto *target = ref->getDecl();
                if (target == index || target == inputs.module.local
                    || target == inputs.table.local
                    || target == inputs.count.local
                    || inputs.rows.count(dyn_cast<VarDecl>(target)))
                    return true;
            }
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        return false;
    }

    const Stmt *rejected = nullptr;

    bool harmless(const Stmt *root, bool beforeCall = false)
    {
        std::vector<const Stmt *> pending{ root };
        while (!pending.empty()) {
            auto *stmt = evaluatedPart(ctx, pending.back());
            pending.pop_back();
            if (!stmt)
                continue;
            rejected = stmt;
            if (isa<LabelStmt, GotoStmt, IndirectGotoStmt>(stmt))
                return false;
            if (isa<ContinueStmt, BreakStmt>(stmt)) {
                auto *target = transferTarget(ctx, stmt);
                if (!target || target == match.loop)
                    return false;
            }
            if (beforeCall) {
                if (isa<ReturnStmt, ForStmt, WhileStmt>(stmt))
                    return false;
                if (auto *loop = dyn_cast<DoStmt>(stmt))
                    if (!loop->getCond()->isIntegerConstantExpr(ctx)
                        || constant(ctx, loop->getCond()).getAsInteger() != 0)
                        return false;
            }
            if (auto *op = dyn_cast<BinaryOperator>(stmt))
                if (op->isAssignmentOp() && protectedTarget(op->getLHS()))
                    return false;
            if (auto *op = dyn_cast<UnaryOperator>(stmt))
                if ((op->isIncrementDecrementOp()
                     || op->getOpcode() == UO_AddrOf)
                    && protectedTarget(op->getSubExpr()))
                    return false;
            if (auto *ref = dyn_cast<DeclRefExpr>(stmt)) {
                if (ref->getDecl() == inputs.table.local)
                    return false;
                if (inputs.rows.count(dyn_cast<VarDecl>(ref->getDecl()))) {
                    const Stmt *use = ref;
                    for (;;) {
                        auto parents = ctx.getParents(*use);
                        if (parents.size() != 1
                            || !(use = parents[0].get<Stmt>()))
                            return false;
                        if (isa<MemberExpr>(use))
                            break;
                        if (!isa<ImplicitCastExpr, ParenExpr>(use))
                            return false;
                    }
                }
            }
            if (auto *call = dyn_cast<CallExpr>(stmt)) {
                auto *callee = call->getDirectCallee();
                if (!callee)
                    return false;
                for (auto *argument : call->arguments()) {
                    auto type = argument->getType();
                    if (type->isPointerType()
                        && type->getPointeeType()->isRecordType()
                        && protectedTarget(argument))
                        return false;
                }
                match.failureHelpers.push_back(callee->getNameAsString());
            }
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        rejected = nullptr;
        return true;
    }

    bool testsFailure(const Expr *condition, const Expr *call) const
    {
        if (!call)
            return false;
        condition = condition->IgnoreParens();
        if (auto *both = dyn_cast<BinaryOperator>(condition);
            both && both->getOpcode() == BO_LAnd) {
            if (!inputs.positiveCount(ctx, both->getLHS()))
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
    }

    const Expr *failureValue(const Expr *condition) const
    {
        auto *value = condition->IgnoreParens();
        if (auto *op = dyn_cast<UnaryOperator>(value))
            if (op->getOpcode() == UO_LNot
                && direct(op->getSubExpr()) == inputs.status)
                return op->getSubExpr()->IgnoreParenImpCasts();
        if (auto *op = dyn_cast<BinaryOperator>(value))
            if (op->getOpcode() == BO_EQ
                && direct(op->getLHS()) == inputs.status)
                return op->getLHS()->IgnoreParenImpCasts();
        return nullptr;
    }

    bool accepts(const Stmt *last, const CallExpr *call)
    {
        if (last == call)
            return true;
        auto *branch = dyn_cast<IfStmt>(last);
        if (!branch || branch->getElse()
            || !testsFailure(branch->getCond(),
                             inputs.status ? failureValue(branch->getCond())
                                           : call))
            return false;
        auto *exit = branch->getThen();
        if (auto *block = dyn_cast<CompoundStmt>(exit)) {
            if (block->body_empty())
                return false;
            for (auto it = block->body_begin(); it != block->body_end() - 1;
                 ++it)
                if (!harmless(*it))
                    return false;
            exit = block->body_back();
        }
        if (auto *ret = dyn_cast<ReturnStmt>(exit)) {
            if (inputs.status && ret->getRetValue()) {
                auto *value = ret->getRetValue();
                auto result = constant(ctx, value).getAsInteger();
                if (!result || *result > 0
                    || (*result != 0
                        && !value->getType()->isSignedIntegerType()))
                    return false;
            }
            return harmless(ret->getRetValue());
        }
        if (auto *jump = dyn_cast<GotoStmt>(exit)) {
            auto *target = jump->getLabel()->getStmt();
            const Stmt *parent = target;
            while (parent) {
                if (parent == match.loop)
                    return false;
                auto parents = ctx.getParents(*parent);
                if (parents.size() > 1)
                    return false;
                parent = parents.empty() ? nullptr : parents[0].get<Stmt>();
            }
            return !ctx.getSourceManager().isBeforeInTranslationUnit(
                target->getBeginLoc(), match.loop->getEndLoc());
        }
        return isa<BreakStmt>(exit);
    }
};

// Match one column in modules[index].field. All columns must refer to the
// same array, the same loop variable and a field of the element type.
const FieldDecl *
column(const Expr *expr, const VarDecl *index, const VarDecl *&array,
       const Operands &inputs)
{
    auto *member = dyn_cast_or_null<MemberExpr>(expr);
    if (!member)
        return nullptr;
    const Expr *baseExpr = strip(member->getBase());
    if (auto *local = dyn_cast_or_null<VarDecl>(direct(baseExpr))) {
        auto alias = inputs.rows.find(local);
        if (alias != inputs.rows.end()) {
            baseExpr = strip(alias->second);
            if (auto *addr = dyn_cast_or_null<UnaryOperator>(baseExpr))
                if (addr->getOpcode() == UO_AddrOf)
                    baseExpr = strip(addr->getSubExpr());
        }
    }
    auto *subscript = dyn_cast_or_null<ArraySubscriptExpr>(baseExpr);
    if (!subscript || direct(subscript->getIdx()) != index)
        return nullptr;
    auto *base = dyn_cast_or_null<VarDecl>(reference(subscript->getBase()));
    if (!base || (array && base != array))
        return nullptr;
    array = base;
    return dyn_cast<FieldDecl>(member->getMemberDecl());
}

// A private mutable array retains its initializer only while all selected
// references read fields by value. Reject pointers escaping its rows.
bool
readOnlyArray(ASTContext &ctx, const VarDecl *array)
{
    if (array->getFormalLinkage() == Linkage::External
        || hasStorageAlias(ctx, array))
        return false;
    std::vector<const Decl *> declarations{ ctx.getTranslationUnitDecl() };
    while (!declarations.empty()) {
        auto *decl = declarations.back();
        declarations.pop_back();
        if (auto *dc = dyn_cast<DeclContext>(decl))
            for (auto *child : dc->decls())
                declarations.push_back(child);
        auto *fn = dyn_cast<FunctionDecl>(decl);
        auto *var = dyn_cast<VarDecl>(decl);
        const Stmt *root = fn && fn->doesThisDeclarationHaveABody()
                               ? fn->getBody()
                           : var ? var->getInit()
                                 : nullptr;
        if (!root)
            continue;
        std::vector<const Stmt *> pending{ root };
        while (!pending.empty()) {
            auto *stmt = evaluatedPart(ctx, pending.back());
            pending.pop_back();
            if (!stmt)
                continue;
            if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
                if (ref->getDecl()->getCanonicalDecl()
                    == array->getCanonicalDecl()) {
                    const Stmt *use = ref;
                    auto next = [&]() -> const Stmt * {
                        do {
                            auto parents = ctx.getParents(*use);
                            if (parents.size() != 1
                                || !(use = parents[0].get<Stmt>()))
                                return nullptr;
                        } while (isa<ImplicitCastExpr, ParenExpr>(use));
                        return use;
                    };
                    auto *sub = dyn_cast_or_null<ArraySubscriptExpr>(next());
                    if (!sub || direct(sub->getBase()) != array)
                        return false;
                    if (!isa_and_nonnull<MemberExpr>(next()))
                        return false;
                    auto parents = ctx.getParents(*use);
                    auto *read = parents.size() == 1
                                     ? parents[0].get<ImplicitCastExpr>()
                                     : nullptr;
                    if (!read || read->getCastKind() != CK_LValueToRValue)
                        return false;
                }
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
    }
    return true;
}

// Require a complete immutable array, including every designated row.
// A partially initialized column can contain an unknown or null getter.
const InitListExpr *
constantRows(ASTContext &ctx, const VarDecl *array, const FieldDecl *field)
{
    if (!array || !field || !array->hasGlobalStorage())
        return nullptr;
    auto *type = ctx.getAsConstantArrayType(array->getType());
    auto *record = type ? type->getElementType()->getAs<RecordType>() : nullptr;
    auto *values =
        dyn_cast_or_null<InitListExpr>(strip(array->getAnyInitializer()));
    if (!record || !values
        || (!type->getElementType().isConstQualified()
            && !readOnlyArray(ctx, array))
        || type->getElementType().isVolatileQualified()
        || field->getParent() != record->getDecl()->getDefinition())
        return nullptr;
    if (values->isSyntacticForm() && values->getSemanticForm())
        values = values->getSemanticForm();
    return type->getSize().getLimitedValue() == values->getNumInits() ? values
                                                                      : nullptr;
}

bool
readRows(ASTContext &ctx, RegistrationLoop &match, const Operands &inputs,
         const VarDecl *index, QualType countType)
{
    auto *count = inputs.count.value->IgnoreParenImpCasts();
    if (inputs.count.local
        && (!inputs.count.local->getType()->isIntegerType()
            || ctx.getIntWidth(inputs.count.local->getType())
                   < ctx.getIntWidth(count->getType())))
        return false;
    if (!countType->isUnsignedIntegerType()
        || !count->getType()->isUnsignedIntegerType()
        || ctx.getIntWidth(countType) < ctx.getIntWidth(count->getType()))
        return false;

    const VarDecl *array = nullptr;
    auto *name = column(inputs.module.value->IgnoreParenImpCasts(), index,
                        array, inputs);
    auto *getter = dyn_cast<CallExpr>(count);
    match.getterCall = getter;
    auto *source = column(getter ? strip(getter->getCallee()) : count, index,
                          array, inputs);
    if (!name || !source || !array->hasGlobalStorage())
        return false;
    const FieldDecl *table = nullptr;
    if (getter) {
        if (inputs.table.value || !inputs.count.local
            || getter->getNumArgs() != 1)
            return false;
        auto *addr = dyn_cast_or_null<UnaryOperator>(strip(getter->getArg(0)));
        if (!addr || addr->getOpcode() != UO_AddrOf
            || direct(addr->getSubExpr()) != inputs.table.local)
            return false;
    }
    else {
        if (!inputs.table.value)
            return false;
        table = column(inputs.table.value->IgnoreParenImpCasts(), index, array,
                       inputs);
        if (!table)
            return false;
    }

    auto *values = constantRows(ctx, array, source);
    if (!values)
        return false;
    auto bound = match.loop ? constant(ctx, match.limit).getAsInteger()
                            : std::optional<int64_t>(values->getNumInits());
    if (!bound || *bound < 1 || *bound > 4096
        || values->getNumInits() != (uint64_t)*bound
        || name->getParent() != source->getParent()
        || (table && table->getParent() != source->getParent()))
        return false;
    for (auto *value : values->inits()) {
        auto *row = dyn_cast_or_null<InitListExpr>(strip(value));
        if (!row || row->getNumInits() <= name->getFieldIndex()
            || row->getNumInits() <= source->getFieldIndex()
            || (table && row->getNumInits() <= table->getFieldIndex()))
            return false;
        auto *module = row->getInit(name->getFieldIndex());
        auto *entry = row->getInit(source->getFieldIndex());
        if (getter && inputs.skipNull
            && entry->isNullPointerConstant(ctx,
                                            Expr::NPC_ValueDependentIsNotNull))
            continue;
        if (getter)
            match.rows.push_back({ module, entry, nullptr, nullptr });
        else
            match.rows.push_back({ module, nullptr,
                                   row->getInit(table->getFieldIndex()),
                                   entry });
    }
    return true;
}
} // namespace

// A lookup may choose any row. Return all possible callees, without
// treating the lookup as a registration or assuming an iteration order.
std::set<std::string>
getterColumn(ASTContext &ctx, const CallExpr *call, const Expr *base)
{
    auto *member =
        dyn_cast<MemberExpr>(call->getCallee()->IgnoreParenImpCasts());
    if (!member)
        return {};
    unsigned tables = 0, counts = 0;
    for (auto *arg : call->arguments()) {
        auto *address = dyn_cast<UnaryOperator>(arg->IgnoreParenImpCasts());
        if (!address || address->getOpcode() != UO_AddrOf)
            return {};
        auto *out = dyn_cast_or_null<VarDecl>(direct(address->getSubExpr()));
        if (!out || !out->hasLocalStorage()
            || out->getType().isVolatileQualified())
            return {};
        if (out->getType()->isIntegerType())
            ++counts;
        else if (out->getType()->isPointerType()
                 && isNativeSymbol(out->getType()->getPointeeType()))
            ++tables;
        else
            return {};
    }
    if (tables != 1 || counts > 1)
        return {};
    if (member->isArrow()) {
        auto *address = dyn_cast<UnaryOperator>(base->IgnoreParenImpCasts());
        if (!address || address->getOpcode() != UO_AddrOf)
            return {};
        base = address->getSubExpr();
    }
    auto *sub = dyn_cast<ArraySubscriptExpr>(base->IgnoreParenImpCasts());
    if (!sub)
        return {};
    auto *field = dyn_cast<FieldDecl>(member->getMemberDecl());
    auto *array = dyn_cast_or_null<VarDecl>(direct(sub->getBase()));
    auto *rows = constantRows(ctx, array, field);
    if (!rows || field->getType().isVolatileQualified())
        return {};
    std::set<std::string> names;
    for (auto *init : rows->inits()) {
        auto *row = dyn_cast_or_null<InitListExpr>(strip(init));
        if (!row || row->getNumInits() <= field->getFieldIndex())
            return {};
        auto *element = row->getInit(field->getFieldIndex());
        auto *getter = dyn_cast_or_null<FunctionDecl>(reference(element));
        if (!getter
            || !ctx.hasSameType(getter->getType(),
                                field->getType()->getPointeeType()))
            return {};
        names.insert(getter->getNameAsString());
    }
    return names;
}

// Recover the possible operands of a rejected walk for review. Reading
// immutable columns alone cannot establish execution or iteration order.
std::optional<RegistrationLoop>
reviewLoopRows(ASTContext &ctx, const CallExpr *call, const Expr *value)
{
    if (call->getNumArgs() != 3 || !value)
        return std::nullopt;
    auto *module = call->getArg(0)->IgnoreParenImpCasts();
    auto *member = dyn_cast<MemberExpr>(module);
    auto *sub = member ? dyn_cast<ArraySubscriptExpr>(strip(member->getBase()))
                       : nullptr;
    auto *index =
        sub ? dyn_cast_or_null<VarDecl>(direct(sub->getIdx())) : nullptr;
    auto *count = countOperand(ctx, call->getArg(2));
    if (!index || !count)
        return std::nullopt;
    Operands inputs{ Operand(module), Operand(call->getArg(1)),
                     Operand(count) };
    inputs.count.value = value;
    RegistrationLoop match{};
    if (!readRows(ctx, match, inputs, index, count->getType()))
        return std::nullopt;
    return match;
}

// Use the loop failure rules for ordinary forwarding helpers too. The
// wrapper must reach this exact call, without changing any operand.
bool
forwardingBody(ASTContext &ctx, const CompoundStmt *body, const CallExpr *call,
               llvm::json::Array &helpers)
{
    Operands inputs{ Operand(call->getArg(0)), Operand(call->getArg(1)),
                     Operand(call->getArg(2)) };
    RegistrationLoop match{};
    FailurePath failure{ ctx, match, nullptr, inputs };
    bool seen = false;
    for (const Stmt *stmt : body->body()) {
        if (auto *branch = dyn_cast<IfStmt>(stmt)) {
            if (seen || branch->getElse()
                || !failure.testsFailure(branch->getCond(), call)
                || !failure.harmless(branch->getThen()))
                return false;
            seen = true;
            continue;
        }
        auto *ret = dyn_cast<ReturnStmt>(stmt);
        auto *expr = ret ? ret->getRetValue() : dyn_cast<Expr>(stmt);
        if (!expr)
            return false;
        expr = expr->IgnoreParenImpCasts();
        if (auto *discard = dyn_cast<CStyleCastExpr>(expr))
            if (discard->getType()->isVoidType())
                expr = discard->getSubExpr()->IgnoreParenImpCasts();
        if (expr == call)
            seen = true;
        else if ((ret && !seen) || !failure.harmless(expr))
            return false;
    }
    if (seen)
        helpers = std::move(match.failureHelpers);
    return seen;
}

std::optional<RegistrationLoop>
registrationLoop(ASTContext &ctx, const CallExpr *call, std::string *rejection)
{
    if (call->getNumArgs() != 3)
        return std::nullopt;
    RegistrationLoop match{};
    match.loop = enclosingLoop(ctx, call, rejection);
    if (!match.loop)
        return std::nullopt;
    auto reject = [&](const Stmt *stmt) -> std::optional<RegistrationLoop> {
        if (rejection && stmt)
            *rejection = location(ctx, stmt->getBeginLoc()) + " "
                         + stmt->getStmtClassName();
        return std::nullopt;
    };
    auto *body = dyn_cast<CompoundStmt>(match.loop->getBody());
    auto *index = loopIndex(ctx, match);
    auto pointer = call->getArg(1)->IgnoreParenImpCasts()->getType();
    if (!body || body->body_empty() || !index || !pointer->isPointerType()
        || !isNativeSymbol(pointer->getPointeeType()))
        return reject(match.loop);
    auto *count = countOperand(ctx, call->getArg(2));
    if (!count)
        return reject(call);
    Operands inputs{ Operand(call->getArg(0)), Operand(call->getArg(1)),
                     Operand(count) };
    auto parents = ctx.getParents(*call);
    const Stmt *parent = parents.size() == 1 ? parents[0].get<Stmt>() : nullptr;
    while (parent && isa<ImplicitCastExpr, ParenExpr>(parent)) {
        parents = ctx.getParents(*parent);
        parent = parents.size() == 1 ? parents[0].get<Stmt>() : nullptr;
    }
    auto *assignment = dyn_cast_or_null<BinaryOperator>(parent);
    auto *initializer =
        parents.size() == 1 ? parents[0].get<VarDecl>() : nullptr;
    if (initializer || (assignment && assignment->isAssignmentOp())) {
        auto *status =
            initializer
                ? initializer
                : dyn_cast_or_null<VarDecl>(direct(assignment->getLHS()));
        if (!status || !status->hasLocalStorage() || status->isStaticLocal()
            || status->getType().isVolatileQualified()
            || !status->getType()->isBooleanType()
            || (initializer
                && initializer->getInit()->IgnoreParenImpCasts() != call)
            || (assignment
                && (assignment->getOpcode() != BO_Assign || status->hasInit())))
            return reject(call);
        // The slot may have escaped before the loop even when its sole
        // visible assignment occurs in the loop.
        auto *owner = dyn_cast<FunctionDecl>(status->getDeclContext());
        if (!owner || !owner->hasBody())
            return reject(call);
        unsigned writes = initializer ? 1 : 0;
        std::vector<const Stmt *> pending{ owner->getBody() };
        while (!pending.empty()) {
            auto *stmt = pending.back();
            pending.pop_back();
            if (!stmt)
                continue;
            if (auto *op = dyn_cast<BinaryOperator>(stmt))
                if (op->isAssignmentOp() && direct(op->getLHS()) == status)
                    ++writes;
            if (auto *op = dyn_cast<UnaryOperator>(stmt))
                if (direct(op->getSubExpr()) == status
                    && (op->isIncrementDecrementOp()
                        || op->getOpcode() == UO_AddrOf))
                    return reject(op);
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        if (writes != 1)
            return reject(call);
        inputs.status = status;
        inputs.registration = call;
    }
    FailurePath failure{ ctx, match, index, inputs };
    if (!inputs.collect(ctx, body, index))
        return reject(inputs.rejected ? inputs.rejected : body);
    if (inputs.status)
        for (auto *operand : { &inputs.module, &inputs.count, &inputs.table })
            if (operand->local && operand->value
                && !ctx.getSourceManager().isBeforeInTranslationUnit(
                    operand->value->getEndLoc(), call->getBeginLoc()))
                return reject(operand->value);

    for (auto *stmt : inputs.other) {
        auto *branch = dyn_cast<IfStmt>(stmt);
        if (branch && !branch->getElse()) {
            auto *neg =
                dyn_cast<UnaryOperator>(branch->getCond()->IgnoreParens());
            const VarDecl *array = nullptr;
            auto *getter = dyn_cast_or_null<CallExpr>(
                inputs.count.value->IgnoreParenImpCasts());
            auto *guard = neg && neg->getOpcode() == UO_LNot
                              ? column(neg->getSubExpr()->IgnoreParenImpCasts(),
                                       index, array, inputs)
                              : nullptr;
            const VarDecl *other = nullptr;
            auto *entry = getter ? column(strip(getter->getCallee()), index,
                                          other, inputs)
                                 : nullptr;
            auto *skip = branch->getThen();
            if (auto *block = dyn_cast<CompoundStmt>(skip))
                if (block->size() == 1)
                    skip = block->body_front();
            if (guard && guard == entry && array == other
                && isa<ContinueStmt>(skip)
                && ctx.getSourceManager().isBeforeInTranslationUnit(
                    branch->getEndLoc(), inputs.count.value->getBeginLoc())) {
                inputs.skipNull = true;
                continue;
            }
        }
        if (!inputs.skipsEmpty(ctx, stmt) && !failure.harmless(stmt, true))
            return reject(isa<CallExpr>(stmt) || !failure.rejected
                              ? stmt
                              : failure.rejected);
    }
    if (!failure.accepts(body->body_back(), call))
        return reject(failure.rejected ? failure.rejected : body->body_back());
    if (!readRows(ctx, match, inputs, index,
                  call->getArg(2)->IgnoreParenImpCasts()->getType()))
        return reject(body);
    return match;
}
} // namespace wamr
