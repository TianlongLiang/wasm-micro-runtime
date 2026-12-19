/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include "clang/AST/ParentMapContext.h"
#include "clang/Basic/SourceManager.h"

using namespace clang;
namespace wamr {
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
enclosingLoop(ASTContext &ctx, const Stmt *stmt)
{
    for (unsigned depth = 0; depth < 20; ++depth) {
        auto parents = ctx.getParents(*stmt);
        if (parents.empty() || !(stmt = parents[0].get<Stmt>()))
            return nullptr;
        if (auto *loop = dyn_cast<ForStmt>(stmt))
            return loop;
    }
    return nullptr;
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

    bool collect(ASTContext &ctx, const CompoundStmt *body)
    {
        for (auto *local : { module.local, table.local, count.local })
            if (local
                && (!local->isLocalVarDecl() || local->isStaticLocal()
                    || local->getType().isVolatileQualified()))
                return false;

        // Only a declaration or a single assignment to a registration
        // operand may precede the call. A getter can fill a null table.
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
                    if (var == count.local && !init)
                        continue;
                    if (!assign(var, init))
                        return false;
                }
            }
            else {
                auto *op = dyn_cast<BinaryOperator>(*it);
                if (!op || op->getOpcode() != BO_Assign
                    || !assign(direct(op->getLHS()), op->getRHS()))
                    return false;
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
        auto *target = direct(expr);
        return target
               && (target == index || target == inputs.module.local
                   || target == inputs.table.local
                   || target == inputs.count.local);
    }

    bool harmless(const Stmt *stmt, unsigned depth = 0)
    {
        stmt = evaluatedPart(ctx, stmt);
        if (!stmt)
            return true;
        if (depth > 80
            || isa<LabelStmt, GotoStmt, IndirectGotoStmt, ContinueStmt>(stmt))
            return false;
        if (auto *op = dyn_cast<BinaryOperator>(stmt))
            if (op->isAssignmentOp() && protectedTarget(op->getLHS()))
                return false;
        if (auto *op = dyn_cast<UnaryOperator>(stmt))
            if ((op->isIncrementDecrementOp() || op->getOpcode() == UO_AddrOf)
                && protectedTarget(op->getSubExpr()))
                return false;
        if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
            if (ref->getDecl() == inputs.table.local)
                return false;
        if (auto *call = dyn_cast<CallExpr>(stmt)) {
            auto *callee = call->getDirectCallee();
            if (!callee)
                return false;
            match.failureHelpers.push_back(callee->getNameAsString());
        }
        for (auto *child : stmt->children())
            if (!harmless(child, depth + 1))
                return false;
        return true;
    }

    bool testsFailure(const Expr *condition, const CallExpr *call) const
    {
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

    bool accepts(const Stmt *last, const CallExpr *call)
    {
        if (last == call)
            return true;
        auto *branch = dyn_cast<IfStmt>(last);
        if (!branch || branch->getElse()
            || !testsFailure(branch->getCond(), call))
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
        if (auto *ret = dyn_cast<ReturnStmt>(exit))
            return harmless(ret->getRetValue());
        if (auto *jump = dyn_cast<GotoStmt>(exit)) {
            auto *target = jump->getLabel()->getStmt();
            const Stmt *parent = target;
            for (unsigned depth = 0; depth < 100 && parent; ++depth) {
                if (parent == match.loop)
                    return false;
                auto parents = ctx.getParents(*parent);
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
column(const Expr *expr, const VarDecl *index, const VarDecl *&array)
{
    auto *member = dyn_cast_or_null<MemberExpr>(expr);
    if (!member)
        return nullptr;
    auto *subscript =
        dyn_cast_or_null<ArraySubscriptExpr>(strip(member->getBase()));
    if (!subscript || direct(subscript->getIdx()) != index)
        return nullptr;
    auto *base = dyn_cast_or_null<VarDecl>(reference(subscript->getBase()));
    if (!base || (array && base != array))
        return nullptr;
    array = base;
    return dyn_cast<FieldDecl>(member->getMemberDecl());
}

bool
readRows(ASTContext &ctx, RegistrationLoop &match, const Operands &inputs,
         const VarDecl *index, QualType countType)
{
    auto *count = inputs.count.value->IgnoreParenImpCasts();
    if (!countType->isUnsignedIntegerType()
        || !count->getType()->isUnsignedIntegerType()
        || ctx.getIntWidth(countType) < ctx.getIntWidth(count->getType()))
        return false;

    const VarDecl *array = nullptr;
    auto *name =
        column(inputs.module.value->IgnoreParenImpCasts(), index, array);
    auto *getter = dyn_cast<CallExpr>(count);
    auto *source =
        column(getter ? strip(getter->getCallee()) : count, index, array);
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
        table = column(inputs.table.value->IgnoreParenImpCasts(), index, array);
        if (!table)
            return false;
    }

    auto *type = ctx.getAsConstantArrayType(array->getType());
    auto *record = type ? type->getElementType()->getAs<RecordType>() : nullptr;
    auto *values = dyn_cast_or_null<InitListExpr>(strip(array->getInit()));
    auto bound = constant(ctx, match.limit).getAsInteger();
    if (!bound || *bound < 1 || *bound > 4096 || !record || !values
        || !type->getElementType().isConstQualified()
        || type->getSize().getLimitedValue() != (uint64_t)*bound)
        return false;
    if (values->isSyntacticForm() && values->getSemanticForm())
        values = values->getSemanticForm();
    if (values->getNumInits() != (uint64_t)*bound)
        return false;
    for (auto *field : { name, source, table })
        if (field && field->getParent() != record->getDecl()->getDefinition())
            return false;
    for (auto *value : values->inits()) {
        auto *row = dyn_cast_or_null<InitListExpr>(strip(value));
        if (!row || row->getNumInits() <= name->getFieldIndex()
            || row->getNumInits() <= source->getFieldIndex()
            || (table && row->getNumInits() <= table->getFieldIndex()))
            return false;
        auto *module = row->getInit(name->getFieldIndex());
        auto *entry = row->getInit(source->getFieldIndex());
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

std::optional<RegistrationLoop>
registrationLoop(ASTContext &ctx, const CallExpr *call)
{
    if (call->getNumArgs() != 3)
        return std::nullopt;
    RegistrationLoop match{};
    match.loop = enclosingLoop(ctx, call);
    if (!match.loop)
        return std::nullopt;
    auto *body = dyn_cast<CompoundStmt>(match.loop->getBody());
    auto *index = loopIndex(ctx, match);
    auto pointer = call->getArg(1)->IgnoreParenImpCasts()->getType();
    if (!body || body->body_empty() || !index || !pointer->isPointerType()
        || !isNativeSymbol(pointer->getPointeeType()))
        return std::nullopt;
    Operands inputs{ Operand(call->getArg(0)), Operand(call->getArg(1)),
                     Operand(call->getArg(2)) };
    FailurePath failure{ ctx, match, index, inputs };
    if (!inputs.collect(ctx, body) || !failure.accepts(body->body_back(), call)
        || !readRows(ctx, match, inputs, index,
                     call->getArg(2)->IgnoreParenImpCasts()->getType()))
        return std::nullopt;
    return match;
}
} // namespace wamr
