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
                            { "volatile", q.isVolatileQualified() },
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
            { "bit_offset", (int64_t)bits },
            { "type", typeFact(ctx, f->getType()) },
            { "location", location(ctx, f->getLocation()) }
        };
        if (f->isBitField())
            item["bit_width"] = (int64_t)f->getBitWidthValue();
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
        { "id", functionId(ctx, f) },
        { "qualified_name", f->getQualifiedNameAsString() },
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
    if (auto *a = f->getAttr<WebAssemblyImportModuleAttr>())
        out["module"] = a->getImportModule().str();
    if (auto *a = f->getAttr<WebAssemblyImportNameAttr>())
        out["field"] = a->getImportName().str();
    if (auto *a = f->getAttr<WebAssemblyExportNameAttr>())
        out["export"] = a->getExportName().str();
    return out;
}

std::string
functionId(ASTContext &ctx, const FunctionDecl *f)
{
    return location(ctx, f->getCanonicalDecl()->getLocation()) + ":"
           + f->getQualifiedNameAsString();
}
}
