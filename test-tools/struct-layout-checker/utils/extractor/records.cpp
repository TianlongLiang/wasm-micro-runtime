/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include <functional>
#include <algorithm>
#include "clang/AST/Attr.h"
#include "clang/AST/RecordLayout.h"
#include "clang/Basic/TargetInfo.h"
#include "clang/Basic/SourceManager.h"
#include "llvm/ADT/SmallString.h"
using namespace clang;
namespace wamr {
// Variable-length array bounds can be evaluated even inside sizeof.
const Stmt *
evaluatedPart(ASTContext &ctx, const Stmt *stmt)
{
    while (stmt) {
        if (auto *trait = dyn_cast<UnaryExprOrTypeTraitExpr>(stmt)) {
            if (trait->getKind() != UETT_SizeOf
                || !trait->getTypeOfArgument()->isVariableArrayType())
                return nullptr;
        }
        if (auto *selection = dyn_cast<GenericSelectionExpr>(stmt)) {
            if (selection->isResultDependent())
                break;
            stmt = selection->getResultExpr();
            continue;
        }
        if (auto *choice = dyn_cast<ChooseExpr>(stmt)) {
            if (choice->isConditionDependent())
                break;
            stmt = choice->getChosenSubExpr();
            continue;
        }
        if (auto *call = dyn_cast<CallExpr>(stmt))
            if (call->isUnevaluatedBuiltinCall(ctx))
                return nullptr;
        break;
    }
    return stmt;
}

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
    r = cast<RecordDecl>(r->getCanonicalDecl());
    std::string name = r->getQualifiedNameAsString();
    if (r->getName().empty()) {
        if (const auto *alias = r->getTypedefNameForAnonDecl())
            name += alias->getNameAsString();
        for (const DeclContext *dc = r->getDeclContext(); dc;
             dc = dc->getParent()) {
            if (const auto *parent = dyn_cast<RecordDecl>(dc)) {
                std::string component = parent->getNameAsString();
                if (component.empty())
                    if (const auto *alias = parent->getTypedefNameForAnonDecl())
                        component = alias->getNameAsString();
                auto site = location(ctx, parent->getLocation());
                std::replace(site.begin(), site.end(), ':', '_');
                name += "/" + component + "@" + site;
            }
        }
    }
    return location(ctx, r->getLocation()) + ":" + name;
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
    // A probe appended after the function cannot name a local typedef.
    if (auto *alias = q->getAs<TypedefType>())
        if (!alias->getDecl()->isDefinedOutsideFunctionOrMethod())
            out["block_scope"] = true;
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
        if (!e->isDefinedOutsideFunctionOrMethod())
            out["block_scope"] = true;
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
    // Storage size alone does not establish the ABI of a bit-precise integer.
    else if (q->isIntegerType() && !q->isBitIntType()) {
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
recordFact(ASTContext &ctx, const RecordDecl *r, bool implementation)
{
    auto *def = r->getDefinition();
    if (def)
        r = def;
    auto &layout = ctx.getASTRecordLayout(r);
    std::string name = r->getNameAsString();
    if (name.empty() && r->getTypedefNameForAnonDecl())
        name = r->getTypedefNameForAnonDecl()->getNameAsString();
    llvm::json::Array fields;
    bool anonymousUnion = false;
    unsigned nextGroup = 0;
    // Each pair identifies one anonymous union and the direct alternative
    // containing a promoted field. One alternative can contain many fields.
    std::vector<std::pair<unsigned, unsigned>> groups;
    std::function<void(const RecordDecl *, uint64_t)> appendFields =
        [&](const RecordDecl *record, uint64_t base) {
            unsigned index = 0;
            auto &partLayout = ctx.getASTRecordLayout(record);
            for (auto *f : record->fields()) {
                uint64_t bits = base + partLayout.getFieldOffset(index++);
                if (record->isUnion() && !groups.empty())
                    groups.back().second = index;
                if (f->isAnonymousStructOrUnion()) {
                    auto *nested = f->getType()->getAs<RecordType>()->getDecl();
                    anonymousUnion |= nested->isUnion();
                    if (nested->isUnion())
                        groups.emplace_back(++nextGroup, 0);
                    appendFields(nested, bits);
                    if (nested->isUnion())
                        groups.pop_back();
                    continue;
                }
                if (f->isBitField() && f->getName().empty())
                    continue;
                llvm::json::Object item{
                    { "name", f->getNameAsString() },
                    { "offset", (int64_t)(bits / ctx.getCharWidth()) },
                    { "type", typeFact(ctx, f->getType()) },
                    { "location", location(ctx, f->getLocation()) }
                };
                if (implementation)
                    item["referenced"] = f->isReferenced();
                if (!groups.empty()) {
                    item["anonymous_union_group"] =
                        (int64_t)groups.front().first;
                    llvm::json::Array path;
                    for (auto [group, alternative] : groups)
                        path.push_back(llvm::json::Array{
                            (int64_t)group, (int64_t)alternative });
                    item["anonymous_union_path"] = std::move(path);
                }
                if (f->isBitField())
                    item["bit_width"] = (int64_t)f->getBitWidth()
                                            ->EvaluateKnownConstInt(ctx)
                                            .getZExtValue();
                fields.push_back(std::move(item));
            }
        };
    appendFields(r, 0);
    return llvm::json::Object{
        { "id", recordId(ctx, r) },
        { "block_scope", !r->isDefinedOutsideFunctionOrMethod() },
        { "name", name },
        { "spelling", ctx.getRecordType(r).getAsString() },
        { "size", (int64_t)layout.getSize().getQuantity() },
        { "align", (int64_t)layout.getAlignment().getQuantity() },
        { "endian", ctx.getTargetInfo().isBigEndian() ? "big" : "little" },
        { "union", r->isUnion() },
        { "anonymous_union", anonymousUnion },
        { "fields", std::move(fields) },
        { "location", location(ctx, r->getLocation()) }
    };
}

// Use one linked identity for declarations, forwarding calls and raw uses.
// An explicit Wasm import name overrides the assembly symbol.
std::optional<llvm::json::Object>
explicitImport(const FunctionDecl *f)
{
    auto *module = f->getAttr<WebAssemblyImportModuleAttr>();
    auto *field = f->getAttr<WebAssemblyImportNameAttr>();
    auto *label = f->getAttr<AsmLabelAttr>();
    if (!module && !field && !label)
        return std::nullopt;
    return llvm::json::Object{
        { "module", module ? module->getImportModule().str() : "env" },
        { "field", field   ? field->getImportName().str()
                   : label ? label->getLabel().str()
                           : f->getNameAsString() }
    };
}

llvm::json::Object
functionFact(ASTContext &ctx, const FunctionDecl *f)
{
    llvm::json::Array params;
    auto *prototype = f->getType()->getAs<FunctionProtoType>();
    for (auto *p : f->parameters()) {
        // In an old-style definition the body can have a float local
        // while the caller passes a double. Clang records both types.
        auto type = p->getType();
        if (p->isKNRPromoted() && prototype
            && params.size() < prototype->getNumParams())
            type = prototype->getParamType(params.size());
        params.push_back(typeFact(ctx, type));
    }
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
        auto identity = explicitImport(f);
        out["import_attributes"] = bool(identity);
        if (identity) {
            out["module"] = std::move((*identity)["module"]);
            out["field"] = std::move((*identity)["field"]);
        }
        else if (f->isReferenced()
                 || !ctx.getSourceManager().isInSystemHeader(
                     f->getLocation())) {
            out["module"] = "env";
            out["field"] = f->getNameAsString();
        }
        else if (f->getFormalLinkage() == Linkage::External)
            out["system_declaration"] = true;
        return out;
    }
    // A direct forwarding expression or an unchanged local result proves a
    // facade. Pointer casts preserve width. Integer arguments may widen within
    // i32. Result casts within i32 allow WASI's errno_t facade.
    auto unwrap = [&](const Expr *e, bool result = false) -> const Expr * {
        while (e) {
            e = e->IgnoreParens();
            auto *cast = dyn_cast<CastExpr>(e);
            if (!cast)
                return e;
            QualType from = cast->getSubExpr()->getType();
            QualType to = cast->getType();
            if (ctx.hasSameUnqualifiedType(from, to)) {
                e = cast->getSubExpr();
                continue;
            }
            if (from->isVoidType() || to->isVoidType() || from->isBitIntType()
                || to->isBitIntType()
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
    if (body && (body->size() == 1 || body->size() == 2)) {
        const Stmt *statement = body->body_back();
        const Expr *expression = dyn_cast<Expr>(statement);
        if (auto *ret = dyn_cast<ReturnStmt>(statement))
            expression = ret->getRetValue();
        else if (!f->getReturnType()->isVoidType())
            return out;
        if (body->size() == 1 && expression
            && f->getReturnType()->isVoidType()) {
            if (auto *cast = dyn_cast<CastExpr>(expression->IgnoreParens()))
                if (cast->getCastKind() == CK_ToVoid)
                    expression = cast->getSubExpr();
        }
        if (body->size() == 2) {
            auto *decl = dyn_cast<DeclStmt>(*body->body_begin());
            auto *local = decl && decl->isSingleDecl()
                              ? dyn_cast<VarDecl>(decl->getSingleDecl())
                              : nullptr;
            auto *ref = dyn_cast_or_null<DeclRefExpr>(unwrap(expression, true));
            if (!local || !local->hasInit() || local->isStaticLocal()
                || local->getType().isVolatileQualified() || !ref
                || ref->getDecl() != local)
                return out;
            expression = local->getInit();
        }
        auto *call = dyn_cast_or_null<CallExpr>(unwrap(expression, true));
        auto *callee = call ? call->getDirectCallee() : nullptr;
        bool forwards = callee && !callee->hasBody() && !f->isVariadic()
                        && call->getNumArgs() >= f->getNumParams();
        llvm::json::Array extras;
        if (forwards) {
            for (unsigned i = 0; i < f->getNumParams(); ++i) {
                auto *arg =
                    dyn_cast_or_null<DeclRefExpr>(unwrap(call->getArg(i)));
                forwards &= arg && arg->getDecl() == f->getParamDecl(i);
            }
            // A facade may supply a constant byte length for its final
            // object pointer. Keep this implicit argument in the ABI model.
            if (call->getNumArgs() != f->getNumParams()) {
                unsigned n = f->getNumParams();
                auto *size = n && call->getNumArgs() == n + 1
                                 ? dyn_cast_or_null<UnaryExprOrTypeTraitExpr>(
                                       unwrap(call->getArg(n)))
                                 : nullptr;
                auto q = n ? f->getParamDecl(n - 1)->getType() : QualType();
                bool length =
                    size && size->getKind() == UETT_SizeOf && !q.isNull()
                    && q->isPointerType() && q->getPointeeType()->isObjectType()
                    && !q->getPointeeType()->isIncompleteType()
                    && !q->getPointeeType()->isVariablyModifiedType()
                    && ctx.hasSameUnqualifiedType(size->getTypeOfArgument(),
                                                  q->getPointeeType())
                    && call->getArg(n)->getType()->isIntegerType()
                    && ctx.getTypeSize(call->getArg(n)->getType()) == 32;
                forwards &= length;
                if (length) {
                    auto extra = typeFact(ctx, call->getArg(n)->getType());
                    extra["implicit_record_length"] = true;
                    extras.push_back(std::move(extra));
                }
            }
        }
        auto identity = forwards ? explicitImport(callee) : std::nullopt;
        if (identity) {
            for (auto &extra : extras)
                out.getArray("params")->push_back(std::move(extra));
            (*identity)["function"] = callee->getNameAsString();
            (*identity)["result"] = typeFact(ctx, callee->getReturnType());
            out["forwarding_import"] = std::move(*identity);
        }
    }
    return out;
}

}
