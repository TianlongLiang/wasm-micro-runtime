/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include <functional>
#include "clang/AST/Attr.h"
#include "clang/Basic/Version.h"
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
isRegistration(const std::string &name)
{
    return name == "wasm_runtime_register_natives"
           || name == "wasm_native_register_natives"
           || name == "wasm_runtime_register_natives_raw"
           || name == "wasm_native_register_natives_raw"
           || name == "wasm_runtime_full_init";
}

static bool
hasRegistrationArguments(const CallExpr *call)
{
    return call->getNumArgs() == 3
           && call->getArg(0)->getType()->isPointerType()
           && call->getArg(1)->getType()->isPointerType()
           && isNativeSymbol(call->getArg(1)->getType()->getPointeeType())
           && call->getArg(2)->getType()->isIntegerType();
}

// Recognize the C library interface in both declaration-only and inline
// headers. The result may point anywhere within the array, so it can carry
// a mutation back to the base but cannot identify a registration prefix.
static const Expr *
searchArray(const Expr *expr)
{
    auto *call = dyn_cast_or_null<CallExpr>(strip(expr));
    auto *fn = call ? call->getDirectCallee() : nullptr;
    if (!fn || fn->getName() != "bsearch" || fn->getNumParams() != 5
        || call->getNumArgs() != 5 || fn->isVariadic()
        || fn->getFormalLinkage() != Linkage::External
        || (fn->hasBody() && !fn->isInlined()))
        return nullptr;
    auto &ctx = fn->getASTContext();
    auto input = ctx.getPointerType(ctx.VoidTy.withConst());
    auto *compare =
        fn->getParamDecl(4)->getType()->getPointeeType().getTypePtrOrNull();
    auto *proto = compare ? compare->getAs<FunctionProtoType>() : nullptr;
    if (!ctx.hasSameType(fn->getReturnType(), ctx.VoidPtrTy) || !proto
        || proto->isVariadic() || proto->getNumParams() != 2
        || !ctx.hasSameType(proto->getReturnType(), ctx.IntTy))
        return nullptr;
    for (unsigned i = 0; i < 2; ++i)
        if (!ctx.hasSameUnqualifiedType(fn->getParamDecl(i)->getType(), input)
            || !ctx.hasSameUnqualifiedType(fn->getParamDecl(i + 2)->getType(),
                                           ctx.getSizeType())
            || !ctx.hasSameUnqualifiedType(proto->getParamType(i), input))
            return nullptr;
    return call->getArg(1);
}

// Collect storage mutations before reading string initializers. A table can
// precede the function that changes one of its backing strings.
class StorageUses : public EvaluatedVisitor<StorageUses>
{
    std::map<const Decl *, std::set<const Decl *>> aliases;
    std::set<const Decl *> storage;

    void references(const Stmt *stmt, std::set<const Decl *> &out)
    {
        stmt = evaluatedPart(ctx, stmt);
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
    using EvaluatedVisitor::EvaluatedVisitor;
    std::set<const Decl *> invalid;
    // Include uses in definitions after the setup routine. A later write or
    // escape can invalidate a static initializer or a once-only flag.
    std::map<const VarDecl *, std::vector<const DeclRefExpr *>> uses;
    bool VisitDeclRefExpr(DeclRefExpr *ref)
    {
        auto *var = dyn_cast<VarDecl>(ref->getDecl());
        if (!var)
            return true;
        auto type = var->getType();
        if ((var->hasGlobalStorage()
             && (type->isIntegerType() || type->isRecordType()))
            || (isa<ParmVarDecl>(var) && type->isPointerType()
                && type->getPointeeType()->isRecordType()))
            uses[var->getCanonicalDecl()].push_back(ref);
        return true;
    }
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
        // Resolve forwarding functions in the main pass before deciding
        // whether their arguments escape.
        if (isRegistration(name) || hasRegistrationArguments(call)
            || searchArray(call))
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
bool
isNativeSymbol(QualType q)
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
// A different declaration can name private storage through an assembler
// label or GNU alias. Such storage needs alias analysis before a local-use
// proof can establish that its initializer or repeat guard is unchanged.
bool
hasStorageAlias(ASTContext &ctx, const VarDecl *storage)
{
    if (storage->hasAttr<AliasAttr>() || storage->hasAttr<AsmLabelAttr>())
        return true;
    auto name = storage->getName();
    std::vector<const Decl *> pending{ ctx.getTranslationUnitDecl() };
    while (!pending.empty()) {
        auto *decl = pending.back();
        pending.pop_back();
        if (auto *scope = dyn_cast<DeclContext>(decl))
            for (auto *child : scope->decls())
                pending.push_back(child);
        if (auto *named = dyn_cast<NamedDecl>(decl)) {
            if (named->getCanonicalDecl() == storage->getCanonicalDecl())
                continue;
            if (auto *alias = named->getAttr<AliasAttr>())
                if (alias->getAliasee() == name)
                    return true;
            if (auto *label = named->getAttr<AsmLabelAttr>())
                if (label->getLabel() == name)
                    return true;
        }
        if (auto *assembly = dyn_cast<FileScopeAsmDecl>(decl)) {
#if CLANG_VERSION_MAJOR >= 21
            if (llvm::StringRef(assembly->getAsmString()).contains(name))
#else
            if (assembly->getAsmString()->getString().contains(name))
#endif
                return true;
        }
    }
    return false;
}

// Fortified headers may provide an inline memset. Require its entire body
// to forward the original destination, byte and size to the builtin.
bool
isByteClear(const CallExpr *call)
{
    auto *fn = call->getDirectCallee();
    if (!fn)
        return false;
    if (fn->getName() == "__builtin___memset_chk")
        return fn->getBuiltinID() && call->getNumArgs() == 4;
    if (call->getNumArgs() != 3)
        return false;
    if (fn->getName() == "__builtin_memset")
        return fn->getBuiltinID();
    if (fn->getName() != "memset" || fn->getNumParams() != 3
        || fn->getFormalLinkage() != Linkage::External)
        return false;
    auto *def = fn->getDefinition();
    if (!def)
        return true;
    auto *body = dyn_cast<CompoundStmt>(def->getBody());
    if (!body || body->size() != 1)
        return false;
    auto *ret = dyn_cast<ReturnStmt>(body->body_front());
    auto *inner =
        ret && ret->getRetValue()
            ? dyn_cast<CallExpr>(ret->getRetValue()->IgnoreParenImpCasts())
            : nullptr;
    auto *callee = inner ? inner->getDirectCallee() : nullptr;
    if (!callee || !callee->getBuiltinID()
        || (callee->getName() != "__builtin_memset"
            && callee->getName() != "__builtin___memset_chk"))
        return false;
    for (unsigned i = 0; i < 3; ++i) {
        auto *arg = inner->getArg(i);
        auto *ref = dyn_cast<DeclRefExpr>(arg->IgnoreParenImpCasts());
        if (!ref || ref->getDecl() != def->getParamDecl(i)
            || !fn->getASTContext().hasSameUnqualifiedType(arg->getType(),
                                                           ref->getType()))
            return false;
    }
    if (inner->getNumArgs() == 3)
        return true;
    auto *size = dyn_cast<CallExpr>(inner->getArg(3)->IgnoreParenImpCasts());
    auto *builtin = size ? size->getDirectCallee() : nullptr;
    return builtin && builtin->getBuiltinID() && size->getNumArgs() == 2
           && (builtin->getName() == "__builtin_object_size"
               || builtin->getName() == "__builtin_dynamic_object_size")
           && reference(size->getArg(0)) == def->getParamDecl(0)
           && !size->getArg(0)->HasSideEffects(fn->getASTContext())
           && size->getArg(1)->isIntegerConstantExpr(fn->getASTContext());
}

class FactsVisitor : public EvaluatedVisitor<FactsVisitor>
{
    StorageUses storageUses;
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
            if (storageUses.invalid.count(variable->getCanonicalDecl())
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
    llvm::json::Object &out;
    std::map<std::string, const FunctionDecl *> funcs;
    std::map<std::string, std::set<std::string>> functionCalls;
    std::map<std::string, std::string> forwarders, forwarderTargets;
    std::set<const CallExpr *> reviewHelpers;
    std::map<std::string, llvm::json::Array> forwarderHelpers;
    std::set<const RecordDecl *> records;
    std::set<std::string> dynamicTables;
    std::set<std::string> dynamicGetters;
    std::set<std::string> externalTables;
    std::set<const ValueDecl *> unstable;
    std::set<const ParmVarDecl *> escapedParameters;
    std::map<const ValueDecl *, const ParmVarDecl *> readerAliases;
    std::vector<const CallExpr *> symbolConsumers;
    std::map<const Expr *, std::pair<std::string, std::string>> searchOrigins;
    std::set<const CallExpr *> loopGetters;
    std::vector<const Stmt *> transfers;
    llvm::json::Array statusGuards;
    std::set<const IfStmt *> guardedSteps;

    // Follow the parameter up to the read, not past it. The value of
    // list[i].symbol can be passed on, the address of that slot cannot.
    bool readsSymbol(const Expr *expr, const ParmVarDecl *root)
    {
        bool field = false, step = false;
        for (;;) {
            auto parents = ctx.getParents(*expr);
            if (parents.size() != 1)
                return false;
            if (auto *branch = parents[0].get<IfStmt>())
                return !field && branch->getCond() == expr;
            if (auto *local = parents[0].get<VarDecl>()) {
                auto type = local->getType()->getPointeeType();
                if (field || !local->hasLocalStorage() || type.isNull()
                    || !type.isConstQualified() || !isNativeSymbol(type)
                    || local->getType().isVolatileQualified())
                    return false;
                readerAliases[local] = root;
                return true; // Check every subsequent use of this alias.
            }
            if (step) {
                if (parents[0].get<CompoundStmt>())
                    return true;
                if (auto *loop = parents[0].get<ForStmt>())
                    return loop->getInc() == expr;
            }
            auto *next = parents[0].get<Expr>();
            if (!next)
                return false;
            if (auto *cast = dyn_cast<ImplicitCastExpr>(next)) {
                if (field && cast->getCastKind() == CK_LValueToRValue)
                    return true;
            }
            else if (isa<ParenExpr>(next)) {
                // Keep following the same value.
            }
            else if (field)
                return false;
            else if (auto *call = dyn_cast<CallExpr>(next)) {
                if (searchArray(call) != expr)
                    return false;
            }
            else if (isa<MemberExpr>(next))
                field = true;
            else if (auto *op = dyn_cast<UnaryOperator>(next)) {
                if (op->getOpcode() == UO_LNot)
                    return true;
                if (op->isIncrementDecrementOp() && reference(expr) == root)
                    step = true;
                else if (op->getOpcode() != UO_Deref
                         && !(op->getOpcode() == UO_AddrOf
                              && isNativeSymbol(expr->getType())))
                    return false;
            }
            else if (auto *op = dyn_cast<BinaryOperator>(next)) {
                if (op->isComparisonOp() || op->isLogicalOp())
                    return true;
                if (step && op->isCommaOp() && op->getLHS() == expr)
                    return true;
                if (!op->isAdditiveOp() && !(step && op->isCommaOp()))
                    return false;
            }
            else if (!isa<ArraySubscriptExpr>(next))
                return false;
            expr = next;
        }
    }
    llvm::json::Array tables, calls, getters, importUses, outputCalls;
    const FunctionDecl *caller = nullptr;
    std::map<const ValueDecl *, const Expr *> aliases;
    std::map<const ValueDecl *, std::set<const ValueDecl *>> dependents;
    using GetterNames = std::set<std::string>;
    std::map<const ValueDecl *, GetterNames> getterAliases;
    std::map<const ValueDecl *, std::string> countGetterAliases;
    std::map<const ValueDecl *, std::map<std::string, const Expr *>> initFields;
    std::set<const ValueDecl *> zeroInitialized;
    struct Getter {
        std::string table, module;
        llvm::json::Value count = nullptr;
        bool dynamic = false;
        bool needsLayout = false;
        bool countOutput = false;
        llvm::json::Value status = nullptr;
    } currentGetter;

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
                        stmt = evaluatedPart(ctx, stmt);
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
            currentGetter.needsLayout |= !portableCount(expr);
        if (value.getAsInteger()) {
            currentGetter.count = std::move(value);
        }
    }
    const IfStmt *exitGuard(const Stmt *exit)
    {
        const Stmt *child = exit;
        for (;;) {
            auto parents = ctx.getParents(*child);
            if (parents.size() != 1)
                return nullptr;
            auto *parent = parents[0].get<Stmt>();
            if (!isa_and_nonnull<CompoundStmt>(parent))
                return dyn_cast_or_null<IfStmt>(parent);
            child = parent;
        }
    }

    const CallExpr *failureTest(const Expr *condition, bool &status)
    {
        condition = condition->IgnoreParens();
        if (auto *call = dyn_cast<CallExpr>(condition)) {
            status = true;
            return call;
        }
        if (auto *ne = dyn_cast<BinaryOperator>(condition))
            if (ne->getOpcode() == BO_NE
                && constant(ctx, ne->getRHS()).getAsInteger() == 0) {
                status = true;
                return dyn_cast<CallExpr>(ne->getLHS()->IgnoreParenImpCasts());
            }
        if (auto *both = dyn_cast<BinaryOperator>(condition))
            if (both->getOpcode() == BO_LAnd)
                condition = both->getRHS()->IgnoreParens();
        if (auto *negation = dyn_cast<UnaryOperator>(condition))
            if (negation->getOpcode() == UO_LNot)
                return dyn_cast<CallExpr>(
                    negation->getSubExpr()->IgnoreParenImpCasts());
        if (auto *equal = dyn_cast<BinaryOperator>(condition))
            if (equal->getOpcode() == BO_EQ
                && constant(ctx, equal->getRHS()).getAsInteger() == 0)
                return dyn_cast<CallExpr>(
                    equal->getLHS()->IgnoreParenImpCasts());
        return nullptr;
    }

    // A Boolean setup reports failure with false, while an integer status
    // can use a negative error code or propagate the nonzero value tested.
    bool reportsFailure(const ReturnStmt *ret, const IfStmt *guard,
                        const Stmt *exit, bool immediate)
    {
        auto *value = ret->getRetValue();
        if (!value) {
            bool status = false;
            auto *call = failureTest(guard->getCond(), status);
            auto *fn = call ? call->getDirectCallee() : nullptr;
            return caller->getReturnType()->isVoidType() && !guard->getElse()
                   && fn && !status
                   && (isRegistration(fn->getNameAsString())
                       || fn->getName() == "wasm_runtime_init"
                       || fn->getReturnType()->isBooleanType());
        }
        if (value->getType()->isPointerType())
            return value->isNullPointerConstant(
                ctx, Expr::NPC_ValueDependentIsNotNull);
        if (!value->getType()->isIntegerType())
            return false;
        if (value->isIntegerConstantExpr(ctx)) {
            auto result = constant(ctx, value).getAsInteger();
            if (!result)
                return false;
            return value->getType()->isBooleanType()
                       ? *result == 0
                       : value->getType()->isSignedIntegerType() && *result < 0;
        }

        auto *then = guard->getThen();
        if (auto *block = dyn_cast<CompoundStmt>(then))
            if (block->size() == 1)
                then = block->body_front();
        if (!immediate || then != exit || value->getType()->isBooleanType())
            return false;
        auto *result = dyn_cast<DeclRefExpr>(value->IgnoreParenImpCasts());
        auto *var = result ? dyn_cast<VarDecl>(result->getDecl()) : nullptr;
        if (!var || !var->hasLocalStorage()
            || var->getType().isVolatileQualified()
            || !ctx.hasSameUnqualifiedType(value->getType(), var->getType()))
            return false;
        const Expr *tested = guard->getCond()->IgnoreParens();
        if (auto *op = dyn_cast<BinaryOperator>(tested)) {
            if (op->getOpcode() != BO_NE)
                return false;
            auto zero = [&](const Expr *e) {
                return e->isIntegerConstantExpr(ctx)
                       && constant(ctx, e).getAsInteger() == 0;
            };
            if (zero(op->getRHS()))
                tested = op->getLHS();
            else if (zero(op->getLHS()))
                tested = op->getRHS();
            else
                return false;
        }
        auto *ref = dyn_cast<DeclRefExpr>(tested->IgnoreParenImpCasts());
        return ref && ref->getDecl() == var;
    }

    // A shared exit may return a local result. Require a failure value
    // initially and one unconditional success assignment after registration.
    bool falseUntilAfter(const Expr *value, const Stmt *site)
    {
        auto *ref = dyn_cast_or_null<DeclRefExpr>(
            value ? value->IgnoreParenImpCasts() : nullptr);
        auto *var = ref ? dyn_cast<VarDecl>(ref->getDecl()) : nullptr;
        if (!var || !var->hasLocalStorage() || !var->getType()->isIntegerType()
            || !ctx.hasSameUnqualifiedType(value->getType(), var->getType())
            || var->getType().isVolatileQualified() || !var->hasInit()
            || !var->getInit()->isIntegerConstantExpr(ctx)
            || (var->getType()->isBooleanType()
                    ? constant(ctx, var->getInit()).getAsInteger() != 0
                    : !var->getType()->isSignedIntegerType()
                          || constant(ctx, var->getInit())
                                     .getAsInteger()
                                     .value_or(0)
                                 >= 0))
            return false;
        bool set = false;
        std::vector<const Stmt *> pending{ caller->getBody() };
        while (!pending.empty()) {
            auto *node = evaluatedPart(ctx, pending.back());
            pending.pop_back();
            if (!node)
                continue;
            if (auto *use = dyn_cast<DeclRefExpr>(node)) {
                if (use->getDecl() == var) {
                    auto *next = nextUse(use);
                    if (auto *op = dyn_cast_or_null<BinaryOperator>(next)) {
                        if (op->isAssignmentOp()
                            && strip(op->getLHS()) == use) {
                            if (set || op->getOpcode() != BO_Assign
                                || nextUse(op) != caller->getBody()
                                || !op->getRHS()->isIntegerConstantExpr(ctx)
                                || (var->getType()->isBooleanType()
                                        ? constant(ctx, op->getRHS())
                                                  .getAsInteger()
                                              == 0
                                        : constant(ctx, op->getRHS())
                                                  .getAsInteger()
                                              != 0)
                                || !ctx.getSourceManager()
                                        .isBeforeInTranslationUnit(
                                            site->getEndLoc(),
                                            op->getBeginLoc()))
                                return false;
                            set = true;
                        }
                    }
                    if (auto *op = dyn_cast_or_null<UnaryOperator>(next))
                        if (op->getOpcode() == UO_AddrOf
                            || op->isIncrementDecrementOp())
                            return false;
                }
            }
            for (auto *child : node->children())
                pending.push_back(child);
        }
        return set;
    }

    // Only straight-line cleanup ending in a failure return can establish
    // that a forward jump cannot skip registration and still succeed.
    bool failureTail(const GotoStmt *jump, const IfStmt *guard,
                     const Stmt *site)
    {
        auto *body = dyn_cast<CompoundStmt>(caller->getBody());
        if (!body)
            return false;
        auto *label = jump->getLabel()->getStmt();
        bool reached = false, immediate = true;
        for (auto *stmt : body->body()) {
            if (stmt == label) {
                reached = true;
                stmt = label->getSubStmt();
            }
            if (!reached)
                continue;
            while (auto *next = dyn_cast<LabelStmt>(stmt))
                stmt = next->getSubStmt();
            if (auto *ret = dyn_cast<ReturnStmt>(stmt))
                return reportsFailure(ret, guard, jump, immediate)
                       || falseUntilAfter(ret->getRetValue(), site);
            if (!isa<CallExpr, NullStmt>(stmt))
                return false;
            immediate = false;
        }
        return false;
    }

    const Stmt *nextUse(const Stmt *use)
    {
        do {
            auto parents = ctx.getParents(*use);
            if (parents.size() != 1 || !(use = parents[0].get<Stmt>()))
                return nullptr;
        } while (isa<ImplicitCastExpr, ParenExpr>(use));
        return use;
    }

    // Resolve a repeat guard through an immutable Boolean snapshot or a
    // visible accessor whose entire body returns the private flag.
    const VarDecl *repeatFlag(const Expr *value,
                              std::set<const DeclRefExpr *> &reads,
                              std::set<const VarDecl *> &visited)
    {
        value = value->IgnoreParenImpCasts();
        if (auto *call = dyn_cast<CallExpr>(value)) {
            auto *fn = call->getDirectCallee();
            auto *def = fn ? fn->getDefinition() : nullptr;
            auto *body = def ? dyn_cast<CompoundStmt>(def->getBody()) : nullptr;
            auto *ret = body && body->size() == 1
                            ? dyn_cast<ReturnStmt>(body->body_front())
                            : nullptr;
            auto *ref = ret && ret->getRetValue()
                            ? dyn_cast<DeclRefExpr>(
                                  ret->getRetValue()->IgnoreParenImpCasts())
                            : nullptr;
            auto *flag = ref ? dyn_cast<VarDecl>(ref->getDecl()) : nullptr;
            if (!def || def->getNumParams() || call->getNumArgs()
                || !def->getReturnType()->isBooleanType() || !flag
                || !flag->hasGlobalStorage())
                return nullptr;
            reads.insert(ref);
            return flag;
        }
        auto *ref = dyn_cast<DeclRefExpr>(value);
        auto *var = ref ? dyn_cast<VarDecl>(ref->getDecl()) : nullptr;
        if (!var || !visited.insert(var).second)
            return nullptr;
        if (var->hasGlobalStorage()) {
            reads.insert(ref);
            return var;
        }
        if (!var->hasLocalStorage() || !var->getType()->isBooleanType()
            || var->getType().isVolatileQualified() || !var->hasInit())
            return nullptr;
        auto parents = ctx.getParents(*var);
        auto *decl = parents.size() == 1 ? parents[0].get<DeclStmt>() : nullptr;
        if (!decl || nextUse(decl) != caller->getBody())
            return nullptr;
        // A snapshot has exactly this one use, preventing reassignment and
        // address escape anywhere in the caller.
        std::vector<const Stmt *> pending{ caller->getBody() };
        while (!pending.empty()) {
            auto *part = pending.back();
            pending.pop_back();
            if (!part)
                continue;
            if (auto *use = dyn_cast<DeclRefExpr>(part))
                if (use->getDecl() == var && use != ref)
                    return nullptr;
            for (auto *child : part->children())
                pending.push_back(child);
        }
        return repeatFlag(var->getInit(), reads, visited);
    }

    // A successful early return is safe only on a repeat of this same
    // setup. Require an initially clear, private flag with one later set.
    bool alreadyRegistered(const ReturnStmt *exit, const IfStmt *guard,
                           const Stmt *site)
    {
        auto *result = exit->getRetValue();
        std::set<const DeclRefExpr *> reads;
        std::set<const VarDecl *> visited;
        auto *flag = repeatFlag(guard->getCond(), reads, visited);
        bool statusReturn = result && !result->getType()->isBooleanType()
                            && caller->getReturnType()->isSignedIntegerType();
        if (statusReturn) {
            auto *body = dyn_cast<CompoundStmt>(caller->getBody());
            bool negativeExit = false;
            std::vector<const Stmt *> pending{ body };
            while (!pending.empty()) {
                auto *stmt = pending.back();
                pending.pop_back();
                if (!stmt)
                    continue;
                if (auto *ret = dyn_cast<ReturnStmt>(stmt)) {
                    auto value =
                        constant(ctx, ret->getRetValue()).getAsInteger();
                    if (!value || *value > 0)
                        return false;
                    negativeExit |= *value < 0;
                }
                for (auto *child : stmt->children())
                    pending.push_back(child);
            }
            if (!negativeExit || constant(ctx, result).getAsInteger() != 0)
                return false;
        }
        if (!result || (!result->getType()->isBooleanType() && !statusReturn)
            || !result->isIntegerConstantExpr(ctx)
            || (!statusReturn
                && constant(ctx, result).getAsInteger().value_or(0) == 0)
            || !flag || !flag->hasGlobalStorage()
            || flag->getFormalLinkage() == Linkage::External
            || hasStorageAlias(ctx, flag) || !flag->getType()->isIntegerType()
            || flag->getType().isVolatileQualified()
            || nextUse(guard) != caller->getBody())
            return false;
        auto *then = guard->getThen();
        if (auto *body = dyn_cast<CompoundStmt>(then))
            if (body->size() == 1)
                then = body->body_front();
        if (then != exit || guard->getElse())
            return false;
        if (auto *init = flag->getAnyInitializer())
            if (constant(ctx, init).getAsInteger() != 0)
                return false;
        bool set = false;
        for (auto *use : storageUses.uses[flag->getCanonicalDecl()]) {
            if (reads.count(use))
                continue;
            auto *op = dyn_cast_or_null<BinaryOperator>(nextUse(use));
            if (set || !op || op->getOpcode() != BO_Assign
                || op->getLHS()->IgnoreParens() != use
                || nextUse(op) != caller->getBody()
                || !op->getRHS()->isIntegerConstantExpr(ctx)
                || constant(ctx, op->getRHS()).getAsInteger().value_or(0) == 0
                || !ctx.getSourceManager().isBeforeInTranslationUnit(
                    site->getEndLoc(), op->getBeginLoc()))
                return false;
            set = true;
        }
        return set;
    }

    // A chain guarded by its previous Boolean result runs each registration
    // whenever it returns true. Accept only direct steps and a final return
    // of that same local, with every reference accounted for.
    void recognizeGuardedSteps(const FunctionDecl *fn)
    {
        guardedSteps.clear();
        auto *body = dyn_cast_or_null<CompoundStmt>(fn->getBody());
        if (!body || body->body_empty()
            || !fn->getReturnType()->isBooleanType())
            return;
        auto *ret = dyn_cast<ReturnStmt>(body->body_back());
        auto *ref = ret && ret->getRetValue()
                        ? dyn_cast<DeclRefExpr>(
                              ret->getRetValue()->IgnoreParenImpCasts())
                        : nullptr;
        auto *flag = ref ? dyn_cast<VarDecl>(ref->getDecl()) : nullptr;
        if (!flag || !flag->hasLocalStorage()
            || !flag->getType()->isBooleanType()
            || flag->getType().isVolatileQualified()
            || !isa_and_nonnull<CallExpr>(strip(flag->getInit())))
            return;
        std::set<const DeclRefExpr *> uses{ ref };
        std::set<const IfStmt *> steps;
        bool declared = false;
        for (auto *stmt : body->body()) {
            if (stmt == ret)
                break;
            if (auto *decl = dyn_cast<DeclStmt>(stmt)) {
                if (declared)
                    return;
                for (auto *d : decl->decls())
                    if (d == flag)
                        declared = true;
                continue;
            }
            auto *branch = dyn_cast<IfStmt>(stmt);
            auto *test = branch ? dyn_cast<DeclRefExpr>(
                                      branch->getCond()->IgnoreParenImpCasts())
                                : nullptr;
            auto *block =
                branch ? dyn_cast<CompoundStmt>(branch->getThen()) : nullptr;
            if (!declared || !branch || branch->getElse() || !test
                || test->getDecl() != flag || !block || block->body_empty())
                return;
            auto *assign = dyn_cast<BinaryOperator>(block->body_back());
            auto *target =
                assign ? dyn_cast<DeclRefExpr>(assign->getLHS()->IgnoreParens())
                       : nullptr;
            auto *call = assign ? dyn_cast<CallExpr>(
                                      assign->getRHS()->IgnoreParenImpCasts())
                                : nullptr;
            if (!assign || assign->getOpcode() != BO_Assign || !target
                || target->getDecl() != flag || !call
                || !call->getDirectCallee()
                || (!isRegistration(call->getDirectCallee()->getNameAsString())
                    && !call->getType()->isBooleanType()))
                return;
            uses.insert(test);
            uses.insert(target);
            std::vector<const Stmt *> pending{ block };
            while (!pending.empty()) {
                auto *part = pending.back();
                pending.pop_back();
                if (!part)
                    continue;
                if (isa<IfStmt, ForStmt, WhileStmt, DoStmt, SwitchStmt,
                        ReturnStmt, GotoStmt, LabelStmt>(part))
                    return;
                for (auto *child : part->children())
                    pending.push_back(child);
            }
            steps.insert(branch);
        }
        if (steps.empty())
            return;
        std::vector<const Stmt *> pending{ body };
        while (!pending.empty()) {
            auto *part = pending.back();
            pending.pop_back();
            if (!part)
                continue;
            if (auto *use = dyn_cast<DeclRefExpr>(part))
                if (use->getDecl() == flag && !uses.count(use))
                    return;
            for (auto *child : part->children())
                pending.push_back(child);
        }
        guardedSteps = std::move(steps);
    }

    bool priorTransfer(const Stmt *site)
    {
        auto &sm = ctx.getSourceManager();
        for (auto *exit : transfers) {
            if (!sm.isBeforeInTranslationUnit(exit->getEndLoc(),
                                              site->getBeginLoc()))
                continue;
            if (isa<BreakStmt, ContinueStmt>(exit)) {
                auto *target = transferTarget(ctx, exit);
                if (!target
                    || !sm.isBeforeInTranslationUnit(target->getEndLoc(),
                                                     site->getBeginLoc()))
                    return true;
                continue;
            }
            auto *guard = exitGuard(exit);
            if (!guard)
                return true;
            auto *jump = dyn_cast<GotoStmt>(exit);
            if (jump) {
                if (!sm.isBeforeInTranslationUnit(
                        site->getEndLoc(), jump->getLabel()->getLocation()))
                    return true;
                if (failureTail(jump, guard, site))
                    continue;
            }
            else if (auto *ret = dyn_cast<ReturnStmt>(exit)) {
                if (reportsFailure(ret, guard, exit, true)
                    || alreadyRegistered(ret, guard, site))
                    continue;
            }
            else
                return true;
            // Preserve the existing convention for a failed registration
            // in an integer-returning wrapper and for a proved getter status.
            auto *other = guard->getElse();
            if (other
                && !sm.isBeforeInTranslationUnit(exit->getEndLoc(),
                                                 other->getBeginLoc()))
                return true;
            bool status = false;
            auto *test = failureTest(guard->getCond(), status);
            auto *callee = test ? test->getDirectCallee() : nullptr;
            if (!callee)
                return true;
            auto name = callee->getNameAsString();
            if (status) {
                // Check the actual getter definition across the selection.
                statusGuards.push_back(name);
                continue;
            }
            if (!isRegistration(name) && !forwarders.count(name))
                return true;
            if (jump)
                continue;
            if (auto *value = cast<ReturnStmt>(exit)->getRetValue()) {
                auto result = constant(ctx, value).getAsInteger();
                if (!result || *result > 0
                    || (*result != 0
                        && !value->getType()->isSignedIntegerType()))
                    return true;
            }
        }
        return false;
    }

    std::pair<bool, bool> registrationGuards(const Stmt *site,
                                             const Expr *count = nullptr)
    {
        statusGuards.clear();
        if (priorTransfer(site))
            return { true, false };
        return executionGuards(site, count);
    }

    // Return whether execution is conditional and whether every guard is
    // count>0.
    std::pair<bool, bool> executionGuards(const Stmt *child,
                                          const Expr *count = nullptr)
    {
        bool conditional = false, countOnly = true;
        for (;;) {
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
            if (auto *branch = dyn_cast<IfStmt>(parent);
                branch && !guardedSteps.count(branch)) {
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
            auto *choice = dyn_cast<ConditionalOperator>(parent);
            auto *loop = dyn_cast<DoStmt>(parent);
            if (isa<WhileStmt, ForStmt, SwitchStmt>(parent)
                || (choice && choice->getCond() != child)
                || (loop
                    && (loop->getBody() != child
                        || !loop->getCond()->isIntegerConstantExpr(ctx)
                        || constant(ctx, loop->getCond()).getAsInteger()
                               != 0))) {
                conditional = true;
                countOnly = false;
            }
            child = parent;
        }
        return { conditional, conditional && countOnly };
    }
    bool referencesUnstable(const Stmt *root)
    {
        std::vector<const Stmt *> pending{ root };
        while (!pending.empty()) {
            auto *stmt = evaluatedPart(ctx, pending.back());
            pending.pop_back();
            if (!stmt)
                continue;
            if (auto *d = dyn_cast<DeclRefExpr>(stmt))
                if (unstable.count(d->getDecl()))
                    return true;
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        return false;
    }
    static bool initArgs(QualType type)
    {
        auto *record = type->getAs<RecordType>();
        if (!record)
            return false;
        auto *decl = record->getDecl();
        auto *alias = decl->getTypedefNameForAnonDecl();
        return decl->getName() == "RuntimeInitArgs"
               || (alias && alias->getName() == "RuntimeInitArgs");
    }

    static bool registrationFieldName(llvm::StringRef field)
    {
        return field == "native_symbols" || field == "n_native_symbols"
               || field == "native_module_name";
    }

    bool registrationField(const MemberExpr *member)
    {
        if (!registrationFieldName(member->getMemberDecl()->getName()))
            return false;
        auto type = member->getBase()->getType();
        return initArgs(member->isArrow() ? type->getPointeeType() : type);
    }

    bool clearsObject(const CallExpr *call, QualType type)
    {
        if (type->isIncompleteType() || !isByteClear(call))
            return false;
        return constant(ctx, call->getArg(1)).getAsInteger() == 0
               && constant(ctx, call->getArg(2)).getAsInteger()
                      == ctx.getTypeSizeInChars(type).getQuantity();
    }

    // A visible helper may configure unrelated fields. A whole-object
    // clear at entry also establishes the initial values for a fresh local.
    bool configuresOnly(const CallExpr *call, unsigned position, bool &clears)
    {
        auto *fn = call->getDirectCallee();
        auto *def = fn ? fn->getDefinition() : nullptr;
        if (!def || position >= def->getNumParams())
            return false;
        auto *param = def->getParamDecl(position);
        auto type = param->getType()->getPointeeType();
        if (type.isNull() || !initArgs(type))
            return false;
        auto *body = dyn_cast<CompoundStmt>(def->getBody());
        for (auto *ref : storageUses.uses[param->getCanonicalDecl()]) {
            auto *use = nextUse(ref);
            if (auto *field = dyn_cast_or_null<MemberExpr>(use)) {
                if (registrationField(field))
                    return false;
                continue;
            }
            auto *zero = dyn_cast_or_null<CallExpr>(use);
            if (!zero || !body || body->body_empty()
                || body->body_front() != zero || !clearsObject(zero, type)
                || strip(zero->getArg(0)) != ref)
                return false;
            clears = true;
        }
        return true;
    }

    bool emptyStaticInitializer(const VarDecl *var)
    {
        if (!var->hasGlobalStorage() || !initArgs(var->getType())
            || var->getFormalLinkage() == Linkage::External
            || hasStorageAlias(ctx, var)
            || var->getType().isVolatileQualified())
            return false;
        if (auto *init = var->getAnyInitializer()) {
            auto *list = dyn_cast<InitListExpr>(strip(init));
            if (!list)
                return false;
            if (list->isSyntacticForm() && list->getSemanticForm())
                list = list->getSemanticForm();
            auto *record =
                var->getType()->getAs<RecordType>()->getDecl()->getDefinition();
            for (auto *field : record->fields()) {
                if (!registrationFieldName(field->getName())
                    || field->getFieldIndex() >= list->getNumInits())
                    continue;
                auto *value = strip(list->getInit(field->getFieldIndex()));
                if (!value
                    || (!isa<ImplicitValueInitExpr>(value)
                        && constant(ctx, value).getAsInteger() != 0))
                    return false;
            }
        }
        for (auto *ref : storageUses.uses[var->getCanonicalDecl()]) {
            auto *use = nextUse(ref);
            if (auto *member = dyn_cast_or_null<MemberExpr>(use)) {
                if (registrationField(member))
                    return false;
                continue;
            }
            auto *address = dyn_cast_or_null<UnaryOperator>(use);
            if (!address || address->getOpcode() != UO_AddrOf)
                return false;
            auto *call = dyn_cast_or_null<CallExpr>(nextUse(address));
            if (!call || !call->getDirectCallee())
                return false;
            if (call->getDirectCallee()->getName() == "wasm_runtime_full_init")
                continue;
            for (unsigned i = 0; i < call->getNumArgs(); ++i) {
                if (strip(call->getArg(i)) != address)
                    continue;
                bool clears = false;
                if (!(i == 0 && clearsObject(call, var->getType()))
                    && !configuresOnly(call, i, clears))
                    return false;
            }
        }
        return true;
    }

    // Static storage can carry registrations when this caller alone assigns
    // its fields before the call and the object never escapes elsewhere.
    bool staticInitializerInCaller(const VarDecl *var, const CallExpr *site)
    {
        if (!var->hasGlobalStorage()
            || var->getFormalLinkage() == Linkage::External
            || hasStorageAlias(ctx, var) || var->getType().isVolatileQualified()
            || !initFields[var].count("n_native_symbols"))
            return false;
        auto &sm = ctx.getSourceManager();
        for (auto *ref : storageUses.uses[var->getCanonicalDecl()]) {
            auto *use = nextUse(ref);
            if (auto *member = dyn_cast_or_null<MemberExpr>(use)) {
                auto *op = dyn_cast_or_null<BinaryOperator>(nextUse(member));
                if (!op || op->getOpcode() != BO_Assign
                    || strip(op->getLHS()) != member
                    || nextUse(op) != caller->getBody()
                    || !sm.isBeforeInTranslationUnit(caller->getBeginLoc(),
                                                     op->getBeginLoc())
                    || !sm.isBeforeInTranslationUnit(op->getEndLoc(),
                                                     site->getBeginLoc()))
                    return false;
                continue;
            }
            auto *address = dyn_cast_or_null<UnaryOperator>(use);
            if (!address || address->getOpcode() != UO_AddrOf)
                return false;
            auto *call = dyn_cast_or_null<CallExpr>(nextUse(address));
            if (call == site)
                continue;
            // A direct, complete zeroing before every field assignment
            // cannot introduce a registration or expose the static object.
            if (!call || !clearsObject(call, var->getType())
                || strip(call->getArg(0)) != address
                || nextUse(call) != caller->getBody()
                || !sm.isBeforeInTranslationUnit(caller->getBeginLoc(),
                                                 call->getBeginLoc()))
                return false;
            for (auto *other : storageUses.uses[var->getCanonicalDecl()])
                if (auto *member = dyn_cast_or_null<MemberExpr>(nextUse(other)))
                    if (!sm.isBeforeInTranslationUnit(call->getEndLoc(),
                                                      member->getBeginLoc()))
                        return false;
        }
        return true;
    }

    bool symbolArray(QualType type)
    {
        auto *array = ctx.getAsArrayType(type);
        return array && isNativeSymbol(array->getElementType());
    }

    bool symbolStorage(QualType type)
    {
        if (auto *array = ctx.getAsArrayType(type))
            type = array->getElementType();
        while (type->isPointerType())
            type = type->getPointeeType();
        return isNativeSymbol(type);
    }

    // Walk the evaluated inputs of a store or escaping argument. Follow the
    // typed sources even when the outer value is a field address, a computed
    // pointer, a compound initializer or an explicit conversion to void *.
    void markModified(const Expr *root, bool escape = true)
    {
        std::vector<const Stmt *> pending{ root };
        std::set<const ValueDecl *> visited;
        while (!pending.empty()) {
            auto *e =
                dyn_cast_or_null<Expr>(evaluatedPart(ctx, pending.back()));
            pending.pop_back();
            if (!e)
                continue;
            if (symbolStorage(e->getType())) {
                auto name = tableName(e);
                if (!name.empty())
                    dynamicTables.insert(name);
                auto origins = getterNames(e);
                dynamicGetters.insert(origins.begin(), origins.end());
            }
            // Const descriptor storage protects the slots, not the rows
            // they point at. Trace writes back through aggregate initializers
            // and local bindings, terminating even for cyclic aliases.
            if (auto *ref = dyn_cast<DeclRefExpr>(e)) {
                auto *var = dyn_cast<VarDecl>(ref->getDecl());
                auto type = ref->getType();
                if (var && visited.insert(var).second
                    && (type->isPointerType() || type->isRecordType()
                        || type->isArrayType())
                    && !initArgs(type) && !symbolArray(type)) {
                    if (aliases.count(var))
                        pending.push_back(aliases[var]);
                    else if (auto *init = var->getAnyInitializer())
                        pending.push_back(init);
                }
            }
            if (auto *member = dyn_cast<MemberExpr>(e)) {
                if (registrationField(member) && symbolStorage(e->getType())) {
                    auto *base = member->isArrow()
                                     ? addressedRecord(member->getBase())
                                     : reference(member->getBase());
                    if (base && visited.insert(base).second)
                        pending.push_back(initFields[base]["native_symbols"]);
                }
            }
            // Reading a pointer field by value does not expose its slot.
            if (auto *cast = dyn_cast<ImplicitCastExpr>(e))
                if (cast->getCastKind() == CK_LValueToRValue
                    && isa<MemberExpr>(strip(cast->getSubExpr()))
                    && !symbolStorage(cast->getType()))
                    continue;
            if (auto *op = dyn_cast<UnaryOperator>(e))
                if (op->getOpcode() == UO_AddrOf) {
                    auto *target = strip(op->getSubExpr());
                    if (auto *ref = dyn_cast<DeclRefExpr>(target)) {
                        if (ref->getType()->isPointerType()
                            || ref->getType()->isIntegerType())
                            unstable.insert(ref->getDecl());
                    }
                    if (auto *member = dyn_cast<MemberExpr>(target)) {
                        auto *object = member->isArrow()
                                           ? addressedRecord(member->getBase())
                                           : reference(member->getBase());
                        if (object && registrationField(member))
                            unstable.insert(object);
                    }
                }
            if (escape)
                if (auto *object = addressedRecord(e))
                    if (initArgs(object->getType()))
                        unstable.insert(object);
            // A later write through a search result also invalidates the
            // array visible at search time, even if its local was rebound.
            if (auto *array = searchArray(e)) {
                auto origin = searchOrigins.find(strip(e));
                if (origin != searchOrigins.end()) {
                    auto &[table, getter] = origin->second;
                    if (!table.empty())
                        dynamicTables.insert(table);
                    if (!getter.empty())
                        dynamicGetters.insert(getter);
                }
                pending.push_back(array);
            }
            // Other calls handle their own arguments, including getter outputs.
            else if (!isa<CallExpr>(e))
                for (auto *child : e->children())
                    pending.push_back(child);
        }
    }

    void observeStore(const ValueDecl *destination, const Expr *value)
    {
        auto *var = dyn_cast_or_null<VarDecl>(destination);
        if (var) {
            auto type = var->getType();
            // The individual fields of an initializer are modelled below.
            // Immutable module rows are validated by registrationLoop.
            if (initArgs(type)
                || (type->isArrayType()
                    && (type.isConstQualified() || symbolArray(type))))
                return;
            if (var->hasLocalStorage() && type->isPointerType()) {
                auto pointee = type->getPointeeType();
                if (searchArray(value))
                    return;
                if (initArgs(pointee) && addressedRecord(value))
                    return;
                if (isNativeSymbol(pointee)
                    && (isa<MemberExpr>(strip(value))
                        || !tableName(value).empty()
                        || !getterName(value).empty()
                        || isa<DeclRefExpr>(strip(value))))
                    return;
            }
        }
        if (value->getType()->isPointerType()
            || value->getType()->isRecordType()
            || value->getType()->isArrayType() || isa<CastExpr>(value))
            markModified(value);
    }
    const Expr *resolve(const Expr *e, unsigned n = 0)
    {
        if (n > 20)
            return nullptr;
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
        stmt = evaluatedPart(ctx, stmt);
        if (!stmt)
            return false;
        if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
            if (storageUses.invalid.count(ref->getDecl()->getCanonicalDecl()))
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
            if (isNativeSymbol(a->getElementType()))
                return v->getNameAsString();
        return "";
    }
    GetterNames getterNames(const Expr *e)
    {
        if (auto *d = reference(e))
            if (getterAliases.count(d))
                return getterAliases[d];
        e = resolve(e);
        if (auto *c = dyn_cast_or_null<CallExpr>(e))
            if (c->getType()->isPointerType()
                && isNativeSymbol(c->getType()->getPointeeType()))
                if (auto *f = c->getDirectCallee())
                    return { f->getNameAsString() };
        return {};
    }
    std::string getterName(const Expr *e)
    {
        auto names = getterNames(e);
        return names.size() == 1 ? *names.begin() : "";
    }
    // A top-level n = getter(&p) overwrites both results of a previous
    // conditional getter. Do not clear instability caused by an escaped slot.
    void refreshGetter(const CallExpr *call, const ValueDecl *output)
    {
        auto *table = dyn_cast<VarDecl>(output);
        auto *assign = dyn_cast_or_null<BinaryOperator>(nextUse(call));
        if (!caller || !table || !table->hasLocalStorage()
            || !unstable.count(table) || call->getNumArgs() != 1
            || !call->getDirectCallee() || !assign
            || assign->getOpcode() != BO_Assign
            || assign->getRHS()->IgnoreParenImpCasts() != call
            || nextUse(assign) != caller->getBody())
            return;
        auto *lhs = dyn_cast<DeclRefExpr>(assign->getLHS()->IgnoreParens());
        auto *count = lhs ? dyn_cast<VarDecl>(lhs->getDecl()) : nullptr;
        if (!count || !count->hasLocalStorage()
            || !count->getType()->isIntegerType())
            return;
        std::vector<const Stmt *> pending{ caller->getBody() };
        while (!pending.empty()) {
            auto *stmt = pending.back();
            pending.pop_back();
            if (!stmt)
                continue;
            if (isa<GotoStmt, IndirectGotoStmt>(stmt))
                return;
            if (auto *op = dyn_cast<UnaryOperator>(stmt)) {
                if (op->getOpcode() == UO_AddrOf) {
                    auto *decl = reference(op->getSubExpr());
                    if (decl == count)
                        return;
                    if (decl == table) {
                        auto *use = dyn_cast_or_null<CallExpr>(nextUse(op));
                        if (!use || !use->getDirectCallee()
                            || use->getNumArgs() != 1
                            || use->getArg(0)->IgnoreParenImpCasts() != op
                            || !ctx.hasSameType(use->getArg(0)->getType(),
                                                op->getType()))
                            return;
                    }
                }
            }
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        unstable.erase(table);
        unstable.erase(count);
    }

    // Alias expressions are evaluated at the definition, not at the call.
    // Never re-evaluate a saved operand using a later write to its source.
    void redefine(const ValueDecl *decl)
    {
        std::vector<const ValueDecl *> pending{ decl };
        while (!pending.empty()) {
            auto it = dependents.find(pending.back());
            pending.pop_back();
            if (it == dependents.end())
                continue;
            for (auto *dependent : it->second) {
                unstable.insert(dependent);
                pending.push_back(dependent);
            }
            dependents.erase(it);
        }
    }

    void rememberDependency(const ValueDecl *decl, const Expr *value)
    {
        if (auto *source = dyn_cast_or_null<DeclRefExpr>(strip(value))) {
            if (auto *var = dyn_cast<VarDecl>(source->getDecl())) {
                dependents[var].insert(decl);
                if (unstable.count(var))
                    unstable.insert(decl);
            }
        }
    }

    void rememberAlias(const ValueDecl *decl, const Expr *value)
    {
        redefine(decl);
        rememberDependency(decl, value);
        // Snapshot the getter before an output variable is reused.
        auto getter = getterNames(value);
        if (!getter.empty())
            getterAliases[decl] = getter;
        else
            getterAliases.erase(decl);
        countGetterAliases.erase(decl);
        aliases[decl] =
            decl->getType()->isPointerType() && !tableName(value).empty()
                ? resolve(value)
                : value;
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
                if (function->getReturnType()->isIntegerType()) {
                    for (auto *p : function->parameters())
                        if (p->getType()->isPointerType()
                            && p->getType()->getPointeeType()->isIntegerType())
                            return "";
                    return function->getNameAsString();
                }
        return "";
    }
    bool positiveCountGuard(const Expr *condition, const Expr *count)
    {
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
        if (auto *tested = unchanged(condition))
            return tested == unchanged(count);
        auto *b = dyn_cast_or_null<BinaryOperator>(strip(condition));
        if (!b || (b->getOpcode() != BO_GT && b->getOpcode() != BO_NE))
            return false;
        auto zero = constant(ctx, b->getRHS()).getAsInteger();
        auto *guarded = unchanged(b->getLHS());
        return zero && *zero == 0 && guarded && guarded == unchanged(count);
    }
    // Require a single unconditional call, with all three original parameters
    // in their original positions. A matching prototype alone proves nothing.
    bool forwardsRegistration(const CallExpr *call, bool *review = nullptr)
    {
        if (!caller || caller->getNumParams() != 3 || call->getNumArgs() != 3)
            return false;
        auto *body = dyn_cast_or_null<CompoundStmt>(caller->getBody());
        if (!body)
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
        if (forwardingBody(ctx, body, call,
                           forwarderHelpers[caller->getNameAsString()]))
            return true;
        if (!review)
            return false;
        // A setup step can prevent the call from running. A reviewer may
        // supply execution evidence only if the operands never escape or
        // change anywhere else in this helper.
        std::vector<const Stmt *> pending{ body };
        while (!pending.empty()) {
            auto *stmt = pending.back();
            pending.pop_back();
            if (!stmt || stmt == call)
                continue;
            if (auto *ref = dyn_cast<DeclRefExpr>(stmt))
                if (isa<ParmVarDecl>(ref->getDecl()))
                    return false;
            for (auto *child : stmt->children())
                pending.push_back(child);
        }
        *review = true;
        return false;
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

    // Opposite signs identify mutually exclusive arms within this caller.
    // Source order alone cannot rank calls that occur on different paths.
    llvm::json::Array branchPath(const Stmt *child)
    {
        llvm::json::Array path;
        while (child) {
            auto parents = ctx.getParents(*child);
            if (parents.size() == 1)
                if (auto *v = parents[0].get<VarDecl>())
                    parents = ctx.getParents(*v);
            if (parents.size() != 1)
                break;
            auto *parent = parents[0].get<Stmt>();
            if (!parent)
                break;
            const Stmt *yes = nullptr, *no = nullptr;
            if (auto *branch = dyn_cast<IfStmt>(parent)) {
                yes = branch->getThen();
                no = branch->getElse();
            }
            else if (auto *choice = dyn_cast<ConditionalOperator>(parent)) {
                yes = choice->getTrueExpr();
                no = choice->getFalseExpr();
            }
            if (child == yes || child == no) {
                int64_t id = parent->getBeginLoc().getRawEncoding();
                if (id)
                    path.push_back(child == yes ? id : -id);
            }
            child = parent;
        }
        return path;
    }

    llvm::json::Object registrationFact(const CallExpr *call,
                                        const std::string &function,
                                        const std::string &mode,
                                        const std::pair<bool, bool> &guards)
    {
        return llvm::json::Object{
            { "caller", caller ? caller->getNameAsString() : "" },
            { "function", function },
            { "mode", mode },
            { "location", location(ctx, call->getExprLoc()) },
            { "conditional", guards.first },
            { "branch_path",
              guards.first ? branchPath(call) : llvm::json::Array{} },
            { "status_guards", llvm::json::Array(statusGuards) },
            { "count_guard", guards.second },
            { "module", nullptr },
            { "table", nullptr },
            { "getter", nullptr },
            { "count", nullptr },
            { "count_getter", nullptr },
            { "unresolved", false }
        };
    }

    bool emitModuleLoop(const CallExpr *call, const std::string &function,
                        const std::string &mode, std::string &rejection)
    {
        auto loop = registrationLoop(ctx, call, &rejection);
        if (!loop && !rejection.empty() && call->getNumArgs() == 3)
            loop = reviewLoopRows(ctx, call, resolve(call->getArg(2)));
        if (!loop)
            return false;
        bool reviewed = !loop->loop;
        auto guards = reviewed ? registrationGuards(call)
                               : registrationGuards(loop->loop);
        bool needsLayout =
            !reviewed
            && (!portableCount(loop->initial) || !portableCount(loop->limit));

        // Publish only after all rows are resolved. A partial expansion
        // cannot establish which providers are visible.
        llvm::json::Array pending;
        for (const auto &row : loop->rows) {
            auto name = stringValue(row.module);
            if (name.empty())
                return false;
            auto item = registrationFact(call, function, mode, guards);
            item["module"] = name;
            item["count_needs_layout"] = needsLayout;
            item["failure_helpers"] = llvm::json::Array(loop->failureHelpers);
            if (row.getter) {
                auto *fn =
                    dyn_cast_or_null<FunctionDecl>(reference(row.getter));
                if (!fn)
                    return false;
                item["getter"] = fn->getNameAsString();
                item["count_getter"] = fn->getNameAsString();
            }
            else {
                auto table = tableName(row.table);
                auto count = constant(ctx, row.count);
                if (table.empty() || !count.getAsInteger()
                    || !portableCount(row.count))
                    return false;
                item["table"] = table;
                item["count"] = std::move(count);
            }
            pending.push_back(std::move(item));
        }
        if (reviewed) {
            auto item = registrationFact(call, function, mode, guards);
            item["review_rows"] = std::move(pending);
            item["loop_rejection"] = rejection;
            item["unresolved"] = true;
            calls.push_back(std::move(item));
            return true;
        }
        if (loop->getterCall)
            loopGetters.insert(loop->getterCall);
        for (auto &item : pending)
            calls.push_back(std::move(item));
        return true;
    }

    void emitCall(const CallExpr *c, const std::string &function,
                  const Expr *module, const Expr *table, const Expr *count,
                  const std::string &mode, bool initUnknown = false)
    {
        std::string rejection;
        if (!initUnknown && emitModuleLoop(c, function, mode, rejection))
            return;
        auto item =
            registrationFact(c, function, mode, registrationGuards(c, count));
        if (!rejection.empty())
            item["loop_rejection"] = rejection;
        if (reviewHelpers.count(c))
            item["review_helper"] = true;
        item["count"] = knownCount(count);
        item["count_getter"] = countGetter(count);
        if (item["count"].getAsInteger() && !portableCount(count))
            item["count_needs_layout"] = true;
        item["unresolved"] = initUnknown || referencesUnstable(module)
                             || referencesUnstable(table)
                             || referencesUnstable(count);
        if (auto name = resolvedStringValue(module); !name.empty())
            item["module"] = name;
        if (auto name = tableName(table); !name.empty())
            item["table"] = name;
        if (auto name = getterName(table); !name.empty())
            item["getter"] = name;
        calls.push_back(std::move(item));
    }

    bool getterBodySafe(const FunctionDecl *function)
    {
        auto *body = dyn_cast_or_null<CompoundStmt>(function->getBody());
        if (!body)
            return false;
        unsigned returns = 0;
        unsigned tableOutputs = 0, countOutputs = 0, moduleOutputs = 0;
        std::set<const ParmVarDecl *> outputs;
        const ReturnStmt *lastReturn = nullptr;
        bool safe = true;
        std::function<void(const Stmt *)> inspect = [&](const Stmt *statement) {
            statement = evaluatedPart(ctx, statement);
            if (!statement || !safe)
                return;
            if (auto *ret = dyn_cast<ReturnStmt>(statement)) {
                ++returns;
                lastReturn = ret;
                if (auto *value = ret->getRetValue()) {
                    if (value->getType()->isIntegerType()) {
                        if (!currentGetter.countOutput)
                            ++countOutputs;
                        else if (!value->isIntegerConstantExpr(ctx))
                            safe = false;
                    }
                    else if (value->getType()->isPointerType()
                             && isNativeSymbol(
                                 value->getType()->getPointeeType())) {
                        safe = !referencesUnstable(value);
                        ++tableOutputs;
                    }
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
                        || strip(assignment->getLHS()) != deref
                        || executionGuards(assignment).first
                        || !outputs.insert(parameter).second) {
                        safe = false;
                        return;
                    }
                    QualType output = parameter->getType()->getPointeeType();
                    const Expr *value = assignment->getRHS();
                    if (output->isPointerType()
                        && isNativeSymbol(output->getPointeeType()))
                        safe = ++tableOutputs == 1 && !referencesUnstable(value)
                               && !tableName(value).empty();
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
        // Never infer a definition for an output the getter did not write.
        for (auto *param : function->parameters()) {
            auto type = param->getType()->getPointeeType();
            if (!type.isNull() && (type->isIntegerType() || symbolStorage(type))
                && !outputs.count(param))
                return false;
        }
        return safe && tableOutputs == 1 && countOutputs <= 1 && returns <= 1
               && (returns ? body->body_back() == lastReturn
                           : function->getReturnType()->isVoidType());
    }

  public:
    void prepareStorage(TranslationUnitDecl *decl)
    {
        storageUses.TraverseDecl(decl);
        storageUses.finish();
    }
    FactsVisitor(ASTContext &ctx, llvm::json::Object &out)
      : EvaluatedVisitor(ctx)
      , storageUses(ctx)
      , out(out)
    {
    }
    bool TraverseFunctionDecl(FunctionDecl *f)
    {
        transfers.clear();
        auto *previous = caller;
        caller = f;
        recognizeGuardedSteps(f);
        auto previousGetter = std::move(currentGetter);
        currentGetter = {};
        bool ok = RecursiveASTVisitor::TraverseFunctionDecl(f);
        if (!currentGetter.table.empty() && f->hasBody()) {
            llvm::json::Object g{
                { "function", f->getNameAsString() },
                { "table", currentGetter.table },
                { "count", std::move(currentGetter.count) },
                { "status", std::move(currentGetter.status) },
                { "module", currentGetter.module.empty()
                                ? llvm::json::Value(nullptr)
                                : llvm::json::Value(currentGetter.module) },
                { "internal", f->getFormalLinkage() == Linkage::Internal },
                { "location", location(ctx, f->getLocation()) }
            };
            g["unresolved"] = currentGetter.dynamic || !getterBodySafe(f);
            if (currentGetter.needsLayout)
                g["count_needs_layout"] = true;
            getters.push_back(std::move(g));
        }
        currentGetter = std::move(previousGetter);
        caller = previous;
        return ok;
    }
    bool VisitStmt(Stmt *statement)
    {
        if (isa<ReturnStmt, GotoStmt, IndirectGotoStmt, BreakStmt,
                ContinueStmt>(statement))
            transfers.push_back(statement);
        currentGetter.dynamic |=
            isa<IfStmt, ForStmt, WhileStmt, DoStmt, SwitchStmt>(statement);
        return true;
    }
    bool VisitFunctionDecl(FunctionDecl *f)
    {
        if (f->isImplicit())
            return true;
        auto key = f->getNameAsString();
        if (!funcs.count(key) || f->isThisDeclarationADefinition()
            || (!f->hasBody() && explicitImport(f)))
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
        // Visiting a write in another function says nothing about whether
        // it executes before this registration. Only arrays designate their
        // own storage, and only immutable integer initializers are constants.
        auto type = v->getType();
        if (!v->hasLocalStorage()
            && ((type->isIntegerType() && !type.isConstQualified())
                || (type->isPointerType() && symbolStorage(type))))
            unstable.insert(v);
        if (auto *array = ctx.getAsArrayType(v->getType()))
            if (isNativeSymbol(array->getElementType())
                && v->getFormalLinkage() == Linkage::External)
                externalTables.insert(v->getNameAsString());
        if (v->hasInit()) {
            observeStore(v, v->getInit());
            rememberAlias(v, v->getInit());
            if (auto *l = dyn_cast_or_null<InitListExpr>(strip(v->getInit()))) {
                if (auto *r = v->getType()->getAs<RecordType>()) {
                    auto *d = r->getDecl()->getDefinition();
                    if (d) {
                        unsigned i = 0;
                        for (auto *f : d->fields()) {
                            if (i < l->getNumInits()) {
                                auto *value = l->getInit(i);
                                initFields[v][f->getNameAsString()] = value;
                                if (initArgs(v->getType())
                                    && registrationFieldName(f->getName()))
                                    rememberDependency(v, value);
                            }
                            ++i;
                        }
                    }
                }
            }
        }
        auto *a = ctx.getAsArrayType(v->getType());
        if (!a || !isNativeSymbol(a->getElementType()) || !v->hasInit())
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
                else if (isa<ImplicitValueInitExpr>(signature)
                         || signature->isNullPointerConstant(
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
        auto *target = dyn_cast<DeclRefExpr>(lhs);
        // Rebinding a local pointer writes its slot, not the registered rows.
        if (!target || !target->getType()->isPointerType())
            markModified(lhs, false);
        auto *member = dyn_cast<MemberExpr>(lhs);
        auto *deref = dyn_cast<UnaryOperator>(lhs);
        bool output =
            deref && deref->getOpcode() == UO_Deref
            && isa_and_nonnull<ParmVarDecl>(reference(deref->getSubExpr()));
        if (!output && !(member && registrationField(member)))
            observeStore(target ? target->getDecl() : nullptr, b->getRHS());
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
            if (b->getOpcode() != BO_Assign || executionGuards(b).first
                || referencesUnstable(b->getRHS()))
                unstable.insert(d->getDecl());
            if (b->getOpcode() == BO_Assign)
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
                if (registrationFieldName(field)) {
                    rememberDependency(base, b->getRHS());
                    if (b->getOpcode() != BO_Assign || executionGuards(b).first
                        || referencesUnstable(b->getRHS()))
                        unstable.insert(base);
                }
            }
        }
        if (auto *u = dyn_cast_or_null<UnaryOperator>(lhs))
            if (u->getOpcode() == UO_Deref && caller) {
                if (isa_and_nonnull<ParmVarDecl>(reference(u->getSubExpr()))) {
                    std::string t = tableName(b->getRHS());
                    if (!t.empty())
                        currentGetter.table = t;
                    auto m = resolvedStringValue(b->getRHS());
                    if (!m.empty())
                        currentGetter.module = m;
                    if (u->getType()->isIntegerType()) {
                        currentGetter.countOutput = true;
                        observeGetterCount(b->getRHS());
                    }
                }
            }
        return true;
    }
    bool VisitUnaryOperator(UnaryOperator *u)
    {
        if (u->isIncrementDecrementOp()) {
            if (auto *v = reference(u->getSubExpr()))
                unstable.insert(v);
            if (auto *member = dyn_cast<MemberExpr>(strip(u->getSubExpr())))
                if (registrationField(member)) {
                    auto *obj = member->isArrow()
                                    ? addressedRecord(member->getBase())
                                    : reference(member->getBase());
                    if (obj)
                        unstable.insert(obj);
                }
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
            currentGetter.table = t;
        }
        if (currentGetter.countOutput)
            currentGetter.status = constant(ctx, r->getRetValue());
        else
            observeGetterCount(r->getRetValue());
        return true;
    }
    bool VisitDeclRefExpr(DeclRefExpr *ref)
    {
        const auto *root = dyn_cast<ParmVarDecl>(ref->getDecl());
        auto alias = readerAliases.find(ref->getDecl());
        if (alias != readerAliases.end())
            root = alias->second;
        if (root) {
            auto type = root->getType()->getPointeeType();
            if (!type.isNull() && type.isConstQualified()
                && isNativeSymbol(type) && !readsSymbol(ref, root))
                escapedParameters.insert(root);
        }
        auto *function = dyn_cast<FunctionDecl>(ref->getDecl());
        if (!function || function->hasBody())
            return true;
        auto identity = explicitImport(function);
        if (!identity)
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
        (*identity)["caller"] = caller ? caller->getNameAsString() : "";
        (*identity)["direct"] = direct;
        (*identity)["location"] = location(ctx, ref->getLocation());
        importUses.push_back(std::move(*identity));
        return true;
    }
    bool VisitCallExpr(CallExpr *c)
    {
        auto *f = c->getDirectCallee();
        std::string name = f ? f->getNameAsString() : "<indirect>";
        if (caller)
            functionCalls[caller->getNameAsString()].insert(name);
        if (auto *array = searchArray(c)) {
            searchOrigins[c] = { tableName(array), getterName(array) };
            return true;
        }
        bool fullInit = name == "wasm_runtime_full_init";
        bool registration = isRegistration(name);
        if (registration && !fullInit) {
            bool review = false;
            if (forwardsRegistration(c, &review)) {
                forwarders[caller->getNameAsString()] =
                    name.find("_raw") == std::string::npos ? "normal" : "raw";
                return true;
            }
            if (indirectRegistration(c))
                return true;
            if (review)
                reviewHelpers.insert(c);
        }
        // A definition in another translation unit can establish whether
        // this is a forwarder. Preserve the call site and its source order.
        bool candidate = !registration && (!f || f->getNumParams() == 3)
                         && hasRegistrationArguments(c);
        if (candidate && f && forwardsRegistration(c)) {
            forwarderTargets[caller->getNameAsString()] = name;
            return true;
        }
        // Store the resolved row origins before examining the loop's
        // mutable arguments. Binding checks the callee for every row.
        if (candidate && f) {
            std::string rejection;
            if (emitModuleLoop(c, name, "candidate", rejection))
                return true;
        }
        // Even a parameter with no local origin can reach an opaque
        // registration via a helper. Defer cross-file lookup and exclude
        // only the indirect getter proved by a complete module loop.
        // WAMR sorts the registered prefix in place. Binding already models
        // this operation, including overlapping views of the same table.
        bool sort = name == "qsort" && caller
                    && caller->getName() == "register_natives"
                    && c->getNumArgs() == 4;
        GetterNames targets;
        if (!f) {
            if (auto *member = dyn_cast<MemberExpr>(
                    c->getCallee()->IgnoreParenImpCasts())) {
                const Expr *row = member->getBase()->IgnoreParenImpCasts();
                if (auto *ref = dyn_cast<DeclRefExpr>(row)) {
                    auto *local = dyn_cast<VarDecl>(ref->getDecl());
                    row = local && local->hasLocalStorage()
                                  && !local->getType().isVolatileQualified()
                                  && !unstable.count(local)
                              ? aliases[local]
                              : nullptr;
                }
                if (row)
                    targets = getterColumn(ctx, c, row);
            }
        }
        if (!f && symbolStorage(c->getType()))
            symbolConsumers.push_back(c);
        else if (!registration && !candidate && !sort && targets.empty()
                 && (!f || !f->hasBody())) {
            for (auto *arg : c->arguments()) {
                if (!symbolStorage(arg->getType())
                    && !symbolStorage(strip(arg)->getType()))
                    continue;
                // The runner obtains plugin tables at runtime. The matching
                // registration is handled by indirectRegistration above.
                auto *address = dyn_cast<UnaryOperator>(strip(arg));
                auto *field =
                    address && address->getOpcode() == UO_AddrOf
                        ? dyn_cast<MemberExpr>(strip(address->getSubExpr()))
                        : nullptr;
                if (!f && caller && caller->getName() == "load_native_lib"
                    && field
                    && field->getMemberDecl()->getName() == "native_symbols"
                    && field->getBase()->getType()->isPointerType()
                    && field->getBase()
                               ->getType()
                               ->getPointeeType()
                               .getAsString()
                           == "struct native_lib")
                    continue;
                symbolConsumers.push_back(c);
                break;
            }
        }
        bool getter = f && f->getReturnType()->isPointerType()
                      && isNativeSymbol(f->getReturnType()->getPointeeType());
        if (f)
            for (auto *p : f->parameters()) {
                auto q = p->getType();
                if (q->isPointerType() && q->getPointeeType()->isPointerType()
                    && isNativeSymbol(q->getPointeeType()->getPointeeType()))
                    getter = true;
            }
        if (getter)
            targets.insert(name);
        getter = !targets.empty();
        for (unsigned i = 0; i < c->getNumArgs(); i++) {
            // Resolve the definition in the complete selection, including
            // readers with a registration-like prototype in a different TU.
            auto *arg = c->getArg(i);
            auto type = arg->getType()->getPointeeType();
            if (!registration && !type.isNull() && type.isConstQualified()
                && isNativeSymbol(type)) {
                auto origins = getterNames(arg);
                if (origins.empty()) {
                    if (tableName(arg).empty())
                        markModified(arg);
                    origins.insert("");
                }
                for (const auto &origin : origins) {
                    auto read = registrationFact(c, name, "reader", {});
                    read["parameter"] = i;
                    read["table"] = tableName(arg);
                    read["getter"] = origin;
                    calls.push_back(std::move(read));
                }
                if (candidate && (!f || !f->hasBody()))
                    symbolConsumers.push_back(c);
                candidate = false;
                continue;
            }
            auto *address =
                dyn_cast_or_null<UnaryOperator>(strip(c->getArg(i)));
            auto *variable = address && address->getOpcode() == UO_AddrOf
                                 ? reference(address->getSubExpr())
                                 : nullptr;
            if (getter && variable) {
                redefine(variable);
                if (executionGuards(c).first)
                    unstable.insert(variable);
            }
            if (getter && variable && variable->getType()->isIntegerType()) {
                if (aliases.count(variable) && strip(aliases[variable]) == c)
                    unstable.insert(
                        variable); // The status overwrites this output.
                countGetterAliases[variable] = name;
                continue;
            }
            if (getter && variable && variable->getType()->isPointerType()
                && isNativeSymbol(variable->getType()->getPointeeType())) {
                // A double pointer can write through its old value. Require
                // the selected body to prove a pure output before rebinding.
                for (const auto &target : targets)
                    outputCalls.push_back(llvm::json::Object{
                        { "function", target },
                        { "location", location(ctx, c->getExprLoc()) } });
                if (targets.size() == 1)
                    refreshGetter(c, variable);
                aliases.erase(variable);
                getterAliases[variable] = targets;
                if (targets.size() > 1)
                    unstable.insert(variable);
                continue;
            }
            if (registration
                || (f && candidate && i == 1
                    && (!tableName(c->getArg(i)).empty()
                        || !getterName(c->getArg(i)).empty())))
                continue;
            if (!variable)
                variable = addressedRecord(c->getArg(i));
            if (variable && initArgs(variable->getType())) {
                bool clears = false;
                if (configuresOnly(c, i, clears)) {
                    if (clears) {
                        if (executionGuards(c).first)
                            unstable.insert(variable);
                        else {
                            initFields.erase(variable);
                            zeroInitialized.insert(variable);
                        }
                    }
                    continue;
                }
            }
            markModified(c->getArg(i));
            if (getter || !variable)
                continue;
            bool zeroInit = i == 0 && clearsObject(c, variable->getType())
                            && !executionGuards(c).first;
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
            auto *storage = dyn_cast_or_null<VarDecl>(v);
            if (storage && emptyStaticInitializer(storage))
                return true;
            if (!storage
                || (!storage->hasLocalStorage()
                    && !staticInitializerInCaller(storage, c))
                || unstable.count(v) || v->getType().isVolatileQualified()) {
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
    void finish(unsigned defaultRegParm, bool implementation)
    {
        llvm::json::Array fs, rs;
        for (auto [name, f] : funcs) {
            auto fact = functionFact(ctx, f);
            llvm::json::Array readers;
            for (auto *param : f->parameters()) {
                auto type = param->getType()->getPointeeType();
                if (!type.isNull() && type.isConstQualified()
                    && isNativeSymbol(type) && !escapedParameters.count(param))
                    readers.push_back(param->getFunctionScopeIndex());
            }
            if (!readers.empty())
                fact["symbol_readers"] = std::move(readers);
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
            if (forwarderHelpers.count(name) && !forwarderHelpers[name].empty())
                fact["forwarder_helpers"] = std::move(forwarderHelpers[name]);
            if (forwarders.count(name))
                fact["registration_forwarder"] = forwarders[name];
            if (forwarderTargets.count(name))
                fact["registration_forwarder_target"] = forwarderTargets[name];
            if (implementation)
                fact["memory_evidence"] = memoryFacts(ctx, f);
            fs.push_back(std::move(fact));
        }
        std::vector<const RecordDecl *> sorted(records.begin(), records.end());
        std::sort(sorted.begin(), sorted.end(), [&](auto *a, auto *b) {
            return recordId(ctx, a) < recordId(ctx, b);
        });
        for (auto *r : sorted)
            rs.push_back(recordFact(ctx, r, implementation));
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
        llvm::json::Array consumers;
        for (auto *call : symbolConsumers) {
            if (loopGetters.count(call))
                continue;
            auto *f = call->getDirectCallee();
            consumers.push_back(llvm::json::Object{
                { "function", f ? f->getNameAsString() : "<indirect>" },
                { "location", location(ctx, call->getExprLoc()) } });
        }
        out["symbol_outputs"] = std::move(outputCalls);
        out["symbol_consumers"] = std::move(consumers);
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
    bool implementation;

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
    explicit Consumer(llvm::json::Object &o, CompilerInstance &compiler,
                      bool implementation)
      : out(o)
      , preprocessor(compiler.getPreprocessor())
      , defaultRegParm(compiler.getCodeGenOpts().NumRegisterParameters)
      , implementation(implementation)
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
            visitor.prepareStorage(ctx.getTranslationUnitDecl());
        visitor.TraverseDecl(ctx.getTranslationUnitDecl());
        if (!ctx.getDiagnostics().hasErrorOccurred()) {
            visitor.finish(defaultRegParm, implementation);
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
    bool implementation;

  public:
    explicit Action(llvm::json::Object &o, bool implementation)
      : out(o)
      , implementation(implementation)
    {
    }
    std::unique_ptr<ASTConsumer> CreateASTConsumer(CompilerInstance &compiler,
                                                   llvm::StringRef) override
    {
        return std::make_unique<Consumer>(out, compiler, implementation);
    }
};
class Factory : public tooling::FrontendActionFactory
{
    llvm::json::Object &out;
    bool implementation;

  public:
    explicit Factory(llvm::json::Object &o, bool implementation)
      : out(o)
      , implementation(implementation)
    {
    }
    std::unique_ptr<FrontendAction> create() override
    {
        return std::make_unique<Action>(out, implementation);
    }
};
}
std::unique_ptr<clang::tooling::FrontendActionFactory>
makeFactAction(llvm::json::Object &out, bool implementation)
{
    return std::make_unique<wamr::Factory>(out, implementation);
}
