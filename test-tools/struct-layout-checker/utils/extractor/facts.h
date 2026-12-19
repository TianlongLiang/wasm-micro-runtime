/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#pragma once
#include "clang/AST/ASTContext.h"
#include "clang/AST/Decl.h"
#include "clang/AST/Expr.h"
#include "llvm/Support/JSON.h"
#include <map>
#include <optional>
#include <set>
#include <string>

namespace wamr {
std::string
location(clang::ASTContext &, clang::SourceLocation);
std::string
recordId(clang::ASTContext &, const clang::RecordDecl *);
llvm::json::Object
typeFact(clang::ASTContext &, clang::QualType, unsigned depth = 0);
llvm::json::Object
recordFact(clang::ASTContext &, const clang::RecordDecl *);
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
bool
unevaluated(clang::ASTContext &, const clang::Expr *);
llvm::json::Value
constant(clang::ASTContext &, const clang::Expr *);
}
