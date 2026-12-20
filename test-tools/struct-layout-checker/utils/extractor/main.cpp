/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "facts.h"
#include "clang/Tooling/CompilationDatabase.h"
#include "clang/Tooling/Tooling.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/raw_ostream.h"

std::unique_ptr<clang::tooling::FrontendActionFactory>
makeFactAction(llvm::json::Object &, bool);
llvm::json::Object readWasm(llvm::StringRef);

int
main(int argc, char **argv)
{
    if (argc < 3) {
        llvm::errs()
            << "usage: wamr-api-extract "
               "native|guest|native-declarations|guest-declarations SOURCE -- "
               "FLAGS... or wasm FILE\n";
        return 2;
    }
    std::string mode = argv[1];
    if (mode == "wasm") {
        if (argc != 3) {
            llvm::errs() << "wasm mode requires exactly one file\n";
            return 2;
        }
        auto facts = readWasm(argv[2]);
        llvm::outs() << llvm::formatv("{0:2}\n",
                                      llvm::json::Value(std::move(facts)));
        return 0;
    }
    bool implementation = mode == "native" || mode == "guest";
    if (mode != "native" && mode != "guest" && mode != "native-declarations"
        && mode != "guest-declarations") {
        llvm::errs() << "unknown mode\n";
        return 2;
    }
    if (argc > 3 && std::string(argv[3]) != "--") {
        llvm::errs() << "compiler flags must follow --\n";
        return 2;
    }
    std::vector<std::string> flags;
    flags.emplace_back("-resource-dir=" WAMR_CLANG_RESOURCE_DIR);
    for (int i = 4; i < argc; i++)
        flags.emplace_back(argv[i]);
    llvm::SmallString<256> cwd;
    if (auto e = llvm::sys::fs::current_path(cwd)) {
        llvm::errs() << e.message() << "\n";
        return 2;
    }
    clang::tooling::FixedCompilationDatabase database(cwd.str(), flags);
    clang::tooling::ClangTool tool(database, { argv[2] });
    llvm::json::Object facts;
    auto action = makeFactAction(facts, implementation);
    int result = tool.run(action.get());
    if (result)
        return 2;
    facts["version"] = 1;
    facts["source"] = argv[2];
    facts["implementation_analysis"] = implementation;
    llvm::outs() << llvm::formatv("{0:2}\n",
                                  llvm::json::Value(std::move(facts)));
    return 0;
}
