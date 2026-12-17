/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include "clang/AST/Attr.h"
#include "clang/AST/RecordLayout.h"
#include "clang/Basic/TargetInfo.h"
#include "clang/Basic/SourceManager.h"
#include "llvm/ADT/SmallString.h"
using namespace clang;
namespace wamr {
std::string
location(ASTContext &ctx, SourceLocation loc)
{
    auto p = ctx.getSourceManager().getPresumedLoc(
        ctx.getSourceManager().getExpansionLoc(loc));
    if (p.isInvalid())
        return "";
    return std::string(p.getFilename()) + ":" + std::to_string(p.getLine())
           + ":" + std::to_string(p.getColumn());
}

std::string
recordId(ASTContext &ctx, const RecordDecl *r)
{
    return location(ctx, r->getCanonicalDecl()->getLocation()) + ":"
           + r->getQualifiedNameAsString();
}

llvm::json::Object
typeFact(ASTContext &ctx, QualType q, unsigned depth)
{
    llvm::json::Object out{ { "spelling", q.getAsString() },
                            { "canonical", q.getCanonicalType().getAsString() },
                            { "const", q.isConstQualified() },
                            { "kind", "unknown" } };
    if (depth > 30 || q.isNull())
        return out;
    if (!q->isIncompleteType() && !q->isFunctionType() && !q->isVoidType()
        && !q->isDependentType()) {
        out["size"] = (int64_t)ctx.getTypeSizeInChars(q).getQuantity();
        out["align"] = (int64_t)ctx.getTypeAlignInChars(q).getQuantity();
    }
    if (q->isVoidType())
        out["kind"] = "void";
    else if (q->isBooleanType()) {
        out["kind"] = "bool";
        out["signed"] = false;
    }
    else if (q->isEnumeralType()) {
        out["kind"] = "enum";
        auto *e = q->getAs<EnumType>()->getDecl();
        if (auto *def = e->getDefinition())
            e = def;
        out["signed"] = !e->getIntegerType().isNull()
                        && e->getIntegerType()->isSignedIntegerType();
        llvm::json::Object values;
        for (auto *v : e->enumerators()) {
            llvm::SmallString<32> text;
            v->getInitVal().toString(text, 10);
            if (v->getInitVal().isSignedIntN(64))
                values[v->getNameAsString()] = v->getInitVal().getSExtValue();
            else
                values[v->getNameAsString()] = text.str().str();
        }
        out["values"] = std::move(values);
    }
    else if (q->isIntegerType()) {
        out["kind"] = "int";
        out["signed"] = q->isSignedIntegerType();
    }
    else if (q->isRealFloatingType())
        out["kind"] = "float";
    else if (q->isPointerType()) {
        out["kind"] = "pointer";
        out["pointee"] = typeFact(ctx, q->getPointeeType(), depth + 1);
    }
    else if (const auto *a = ctx.getAsArrayType(q)) {
        out["kind"] = "array";
        if (auto *fixed = dyn_cast<ConstantArrayType>(a))
            out["count"] = (int64_t)fixed->getSize().getZExtValue();
        out["element"] = typeFact(ctx, a->getElementType(), depth + 1);
    }
    else if (auto *r = q->getAs<RecordType>()) {
        out["kind"] = "record";
        out["record"] = recordId(ctx, r->getDecl());
    }
    return out;
}

llvm::json::Object
recordFact(ASTContext &ctx, const RecordDecl *r)
{
    auto *def = r->getDefinition();
    if (def)
        r = def;
    auto &layout = ctx.getASTRecordLayout(r);
    std::string name = r->getNameAsString();
    if (name.empty() && r->getTypedefNameForAnonDecl())
        name = r->getTypedefNameForAnonDecl()->getNameAsString();
    llvm::json::Array fields;
    unsigned index = 0;
    for (auto *f : r->fields()) {
        uint64_t bits = layout.getFieldOffset(index++);
        llvm::json::Object item{
            { "name", f->getNameAsString() },
            { "offset", (int64_t)(bits / ctx.getCharWidth()) },
            { "type", typeFact(ctx, f->getType()) },
            { "location", location(ctx, f->getLocation()) }
        };
        if (f->isBitField())
            item["bit_width"] = (int64_t)f->getBitWidth()
                                    ->EvaluateKnownConstInt(ctx)
                                    .getZExtValue();
        fields.push_back(std::move(item));
    }
    return llvm::json::Object{
        { "id", recordId(ctx, r) },
        { "name", name },
        { "spelling", ctx.getRecordType(r).getAsString() },
        { "size", (int64_t)layout.getSize().getQuantity() },
        { "align", (int64_t)layout.getAlignment().getQuantity() },
        { "endian", ctx.getTargetInfo().isBigEndian() ? "big" : "little" },
        { "union", r->isUnion() },
        { "fields", std::move(fields) },
        { "location", location(ctx, r->getLocation()) }
    };
}

llvm::json::Object
functionFact(ASTContext &ctx, const FunctionDecl *f)
{
    llvm::json::Array params;
    for (auto *p : f->parameters())
        params.push_back(typeFact(ctx, p->getType()));
    llvm::json::Object out{
        { "name", f->getNameAsString() },
        { "calling_convention",
          f->getType()->getAs<FunctionType>()->getCallConv() == CC_C
              ? "c"
              : "unsupported" },
        { "result", typeFact(ctx, f->getReturnType()) },
        { "params", std::move(params) },
        { "variadic", f->isVariadic() },
        { "defined", f->isDefined() },
        { "internal", f->getFormalLinkage() == Linkage::Internal },
        { "location", location(ctx, f->getLocation()) }
    };
    if (!f->hasBody()) {
        auto *module = f->getAttr<WebAssemblyImportModuleAttr>();
        auto *field = f->getAttr<WebAssemblyImportNameAttr>();
        if (module || field
            || !ctx.getSourceManager().isInSystemHeader(f->getLocation())) {
            out["module"] = module ? module->getImportModule().str() : "env";
            out["field"] =
                field ? field->getImportName().str() : f->getNameAsString();
        }
        return out;
    }
    // Only a single, direct forwarding expression proves a typed facade.
    // Pointer casts preserve width. Integer arguments may widen within i32.
    // Result casts within i32 allow WASI's errno_t facade.
    auto unwrap = [&](const Expr *e, bool result = false) -> const Expr * {
        while (e) {
            e = e->IgnoreParens();
            auto *cast = dyn_cast<CastExpr>(e);
            if (!cast)
                return e;
            QualType from = cast->getSubExpr()->getType();
            QualType to = cast->getType();
            if (from->isVoidType() || to->isVoidType()
                || !(from->isIntegerType() || from->isPointerType())
                || !(to->isIntegerType() || to->isPointerType())
                || (ctx.getTypeSize(from) != ctx.getTypeSize(to)
                    && !(from->isIntegerType() && to->isIntegerType()
                         && ctx.getTypeSize(from) <= 32
                         && (result ? ctx.getTypeSize(to) <= 32
                                    : ctx.getTypeSize(to) == 32))))
                return nullptr;
            e = cast->getSubExpr();
        }
        return nullptr;
    };
    auto *body = dyn_cast_or_null<CompoundStmt>(f->getBody());
    if (body && body->size() == 1) {
        const Stmt *statement = *body->body_begin();
        const Expr *expression = dyn_cast<Expr>(statement);
        if (auto *ret = dyn_cast<ReturnStmt>(statement))
            expression = ret->getRetValue();
        auto *call = dyn_cast_or_null<CallExpr>(unwrap(expression, true));
        auto *callee = call ? call->getDirectCallee() : nullptr;
        bool forwards = callee && !callee->hasBody() && !f->isVariadic()
                        && call->getNumArgs() == f->getNumParams();
        if (forwards) {
            for (unsigned i = 0; i < call->getNumArgs(); ++i) {
                auto *arg =
                    dyn_cast_or_null<DeclRefExpr>(unwrap(call->getArg(i)));
                forwards &= arg && arg->getDecl() == f->getParamDecl(i);
            }
        }
        auto *module =
            callee ? callee->getAttr<WebAssemblyImportModuleAttr>() : nullptr;
        auto *field =
            callee ? callee->getAttr<WebAssemblyImportNameAttr>() : nullptr;
        if (forwards && (module || field))
            out["forwarding_import"] = llvm::json::Object{
                { "module", module ? module->getImportModule().str() : "env" },
                { "field", field ? field->getImportName().str()
                                 : callee->getNameAsString() },
                { "function", callee->getNameAsString() }
            };
    }
    return out;
}

}
