/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include "clang/AST/RecursiveASTVisitor.h"

using namespace clang;
namespace wamr {
namespace {
// Body observations describe memory representation. They do not establish
// runtime bounds or prove that a validation dominates every memory access.
class MemoryFacts : public RecursiveASTVisitor<MemoryFacts>
{
    ASTContext &ctx;
    const FunctionDecl *function;
    std::map<const ValueDecl *, const Expr *> aliases;
    std::set<const ValueDecl *> modified;
    llvm::json::Array observations;
    std::map<const ParmVarDecl *, unsigned> uses, handleUses;
    std::set<const ParmVarDecl *> convertedOrDiscarded;
    std::vector<const Expr *> returned;
    bool convertedReturn = false;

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
    void add(const ParmVarDecl *p, llvm::json::Object value)
    {
        if (!p || p->getFunctionScopeIndex() == 0)
            return;
        value["param"] = (int64_t)p->getFunctionScopeIndex() - 1;
        value["reason"] = "compiler-observed wrapper body";
        observations.push_back(std::move(value));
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
        if (depth > 20)
            return false;
        if (!expr)
            return false;
        expr = expr->IgnoreParens();
        if (auto *cast = dyn_cast<CastExpr>(expr)) {
            auto q = cast->getType();
            if (q->isIntegerType() && ctx.getTypeSize(q) < 32)
                return false;
            return offsetResult(cast->getSubExpr(), depth + 1);
        }
        if (auto *ref = dyn_cast<DeclRefExpr>(expr)) {
            auto alias = aliases.find(ref->getDecl());
            if (alias != aliases.end())
                return !modified.count(ref->getDecl())
                       && offsetResult(alias->second, depth + 1);
        }
        if (auto *branch = dyn_cast<ConditionalOperator>(expr))
            return offsetResult(branch->getTrueExpr(), depth + 1)
                   && offsetResult(branch->getFalseExpr(), depth + 1);
        if (auto *call = dyn_cast<CallExpr>(expr)) {
            auto *callee = call->getDirectCallee();
            if (callee
                && callee->getNameAsString()
                       == "wasm_runtime_addr_native_to_app") {
                convertedReturn = true;
                return true;
            }
        }
        auto zero = constant(ctx, expr).getAsInteger();
        return zero && *zero == 0;
    }

  public:
    MemoryFacts(ASTContext &ctx, const FunctionDecl *function)
      : ctx(ctx)
      , function(function)
    {
    }
    bool VisitVarDecl(VarDecl *decl)
    {
        if (decl->hasInit())
            aliases[decl] = decl->getInit();
        return true;
    }
    bool VisitBinaryOperator(BinaryOperator *op)
    {
        if (op->isLogicalOp()) {
            if (auto *p = directParameter(op->getLHS()))
                ++handleUses[p];
            if (auto *p = directParameter(op->getRHS()))
                ++handleUses[p];
        }
        if (op->getOpcode() == BO_EQ || op->getOpcode() == BO_NE) {
            for (unsigned reverse = 0; reverse != 2; ++reverse) {
                auto *ptr = reverse ? op->getRHS() : op->getLHS();
                auto *zero = reverse ? op->getLHS() : op->getRHS();
                if (zero->isNullPointerConstant(
                        ctx, Expr::NPC_ValueDependentIsNotNull))
                    if (auto *p = directParameter(ptr))
                        ++handleUses[p];
            }
        }
        if (op->isAssignmentOp())
            if (auto *d = dyn_cast_or_null<DeclRefExpr>(strip(op->getLHS()))) {
                // Single assignment temporaries are common for checked sizes.
                // Reassignments cannot reuse an earlier expression as evidence.
                if (aliases.count(d->getDecl()))
                    modified.insert(d->getDecl());
                else
                    aliases[d->getDecl()] = op->getRHS();
            }
        return true;
    }
    bool VisitDeclRefExpr(DeclRefExpr *ref)
    {
        if (auto *p = dyn_cast<ParmVarDecl>(ref->getDecl()))
            ++uses[p];
        return true;
    }
    bool VisitUnaryOperator(UnaryOperator *op)
    {
        if (op->getOpcode() == UO_LNot)
            if (auto *p = directParameter(op->getSubExpr()))
                ++handleUses[p];
        if (op->isIncrementDecrementOp() || op->getOpcode() == UO_AddrOf)
            if (auto *d =
                    dyn_cast_or_null<DeclRefExpr>(strip(op->getSubExpr())))
                modified.insert(d->getDecl());
        return true;
    }
    bool VisitIfStmt(IfStmt *branch)
    {
        if (auto *p = directParameter(branch->getCond()))
            ++handleUses[p];
        return true;
    }
    bool VisitReturnStmt(ReturnStmt *ret)
    {
        if (ret->getRetValue())
            returned.push_back(ret->getRetValue());
        return true;
    }
    bool VisitCStyleCastExpr(CStyleCastExpr *cast)
    {
        if (cast->getType()->isVoidType()) {
            if (auto *p = directParameter(cast->getSubExpr())) {
                ++handleUses[p];
                convertedOrDiscarded.insert(p);
            }
        }
        auto *call = dyn_cast_or_null<CallExpr>(strip(cast->getSubExpr()));
        auto *callee = call ? call->getDirectCallee() : nullptr;
        if (callee
            && callee->getNameAsString() == "wasm_runtime_addr_app_to_native"
            && cast->getType()->isPointerType()) {
            auto pointee = cast->getType()->getPointeeType();
            if (!pointee->isVoidType())
                add(parameter(lastArg(call)),
                    llvm::json::Object{
                        { "kind", "offset" },
                        { "native_type", typeFact(ctx, pointee) } });
        }
        return true;
    }
    bool VisitCallExpr(CallExpr *call)
    {
        auto *callee = call->getDirectCallee();
        if (!callee)
            return true;
        auto name = callee->getNameAsString();
        if (name == "wasm_runtime_addr_native_to_app") {
            if (auto *p = directParameter(lastArg(call))) {
                ++handleUses[p];
                convertedOrDiscarded.insert(p);
            }
        }
        if (name == "wasm_runtime_addr_app_to_native"
            || name == "wasm_runtime_validate_app_addr") {
            auto *expr = resolve(lastArg(
                call, name == "wasm_runtime_validate_app_addr" ? 2 : 1));
            if (auto *member = dyn_cast_or_null<MemberExpr>(expr)) {
                if (auto *field = dyn_cast<FieldDecl>(member->getMemberDecl()))
                    observations.push_back(llvm::json::Object{
                        { "record", recordId(ctx, field->getParent()) },
                        { "offset_field", field->getNameAsString() } });
            }
        }
        if (name != "wasm_runtime_validate_native_addr"
            || call->getNumArgs() != 3)
            return true;
        if (auto *handle = directParameter(call->getArg(1)))
            ++handleUses[handle];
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
    llvm::json::Array finish()
    {
        if (function->hasBody())
            TraverseStmt(function->getBody());
        for (auto *p : function->parameters())
            if (p->getType()->isPointerType() && convertedOrDiscarded.count(p)
                && uses[p] == handleUses[p])
                add(p, llvm::json::Object{ { "kind", "opaque_handle" } });
        bool resultKnown = !returned.empty();
        for (auto *expr : returned)
            resultKnown &= offsetResult(expr);
        if (resultKnown && convertedReturn)
            observations.push_back(
                llvm::json::Object{ { "kind", "result_offset" } });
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
