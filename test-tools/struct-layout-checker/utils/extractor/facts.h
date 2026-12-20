/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#pragma once
#include "clang/AST/ASTContext.h"
#include "clang/AST/Decl.h"
#include "clang/AST/Expr.h"
#include "clang/AST/RecursiveASTVisitor.h"
#include "llvm/Support/JSON.h"
#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

namespace wamr {
// A complete walk over a constant array. Each row supplies either a
// getter or a table and count. Resolution and reporting stay with the caller.
struct RegistrationLoop {
    struct Row {
        const clang::Expr *module, *getter, *table, *count;
    };
    const clang::ForStmt *loop;
    const clang::CallExpr *getterCall;
    const clang::Expr *initial, *limit;
    std::vector<Row> rows;
    llvm::json::Array failureHelpers;
};
const clang::Stmt *
transferTarget(clang::ASTContext &, const clang::Stmt *);
std::optional<RegistrationLoop>
registrationLoop(clang::ASTContext &, const clang::CallExpr *,
                 std::string *rejection = nullptr);
std::optional<RegistrationLoop>
reviewLoopRows(clang::ASTContext &, const clang::CallExpr *,
               const clang::Expr *);
bool
forwardingBody(clang::ASTContext &, const clang::CompoundStmt *,
               const clang::CallExpr *, llvm::json::Array &);
std::set<std::string>
getterColumn(clang::ASTContext &, const clang::CallExpr *, const clang::Expr *);
bool isNativeSymbol(clang::QualType);
bool
hasStorageAlias(clang::ASTContext &, const clang::VarDecl *);
bool
isByteClear(const clang::CallExpr *);

std::string
location(clang::ASTContext &, clang::SourceLocation);
std::string
recordId(clang::ASTContext &, const clang::RecordDecl *);
llvm::json::Object
typeFact(clang::ASTContext &, clang::QualType, unsigned depth = 0);
llvm::json::Object
recordFact(clang::ASTContext &, const clang::RecordDecl *,
           bool implementation = true);
llvm::json::Object
functionFact(clang::ASTContext &, const clang::FunctionDecl *);
std::optional<llvm::json::Object>
explicitImport(const clang::FunctionDecl *);
llvm::json::Array
memoryFacts(clang::ASTContext &, const clang::FunctionDecl *);
const clang::Expr *
strip(const clang::Expr *);
const clang::ValueDecl *
reference(const clang::Expr *);
const clang::Stmt *
evaluatedPart(clang::ASTContext &, const clang::Stmt *);

// Apply the same expression selection before recording mutations, aliases,
// calls and pointer uses. Unselected subtrees must contribute no evidence.
template<typename Derived>
class EvaluatedVisitor : public clang::RecursiveASTVisitor<Derived>
{
  protected:
    clang::ASTContext &ctx;

  public:
    explicit EvaluatedVisitor(clang::ASTContext &ctx)
      : ctx(ctx)
    {
    }
    bool dataTraverseStmtPre(clang::Stmt *stmt)
    {
        auto *part = evaluatedPart(ctx, stmt);
        if (part == stmt)
            return true;
        if (part)
            this->getDerived().TraverseStmt(const_cast<clang::Stmt *>(part));
        return false;
    }
};

llvm::json::Value
constant(clang::ASTContext &, const clang::Expr *);
}
