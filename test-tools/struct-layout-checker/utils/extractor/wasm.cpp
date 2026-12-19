/*
 * Copyright (C) 2026 Intel Corporation. All rights reserved.
 * SPDX-License-Identifier: Apache-2.0 WITH LLVM-exception
 */

#include "llvm/Config/llvm-config.h"
#include "llvm/Object/Wasm.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/MemoryBuffer.h"

using namespace llvm;

static const char *
valueType(wasm::ValType type)
{
    using V = wasm::ValType;
    switch (type) {
        case V::I32:
            return "i32";
        case V::I64:
            return "i64";
        case V::F32:
            return "f32";
        case V::F64:
            return "f64";
        case V::V128:
            return "v128";
        case V::EXTERNREF:
            return "externref";
        case V::FUNCREF:
            return "funcref";
        default:
            return "unsupported";
    }
}

static json::Array
valueTypes(ArrayRef<wasm::ValType> types)
{
    json::Array out;
    for (auto type : types)
        out.push_back(valueType(type));
    return out;
}

json::Object
readWasm(StringRef path)
{
    ExitOnError check("wasm: ");
    auto buffer = check(errorOrToExpected(MemoryBuffer::getFile(path)));
    auto object =
        check(object::ObjectFile::createObjectFile(buffer->getMemBufferRef()));
    auto *mod = dyn_cast<object::WasmObjectFile>(object.get());
    if (!mod || mod->isRelocatableObject())
        check(createStringError(inconvertibleErrorCode(),
                                "expected linked core Wasm module"));

    json::Array imports;
    bool memory64 = false;
    for (const auto &feature : mod->getTargetFeatures())
        memory64 |= feature.Prefix == '+' && feature.Name == "memory64";
    for (auto &memory : mod->memories())
        memory64 |= (memory.Flags & wasm::WASM_LIMITS_FLAG_IS_64) != 0;
    for (const auto &entry : mod->imports()) {
        json::Object row{ { "ordinal", imports.size() },
                          { "module", entry.Module.str() },
                          { "field", entry.Field.str() } };
        switch (entry.Kind) {
            case wasm::WASM_EXTERNAL_FUNCTION:
            {
                if (entry.SigIndex >= mod->types().size())
                    check(createStringError(inconvertibleErrorCode(),
                                            "invalid function type index"));
                const auto &sig = mod->types()[entry.SigIndex];
#if LLVM_VERSION_MAJOR >= 19
                if (sig.Kind != wasm::WasmSignature::Function)
                    check(createStringError(inconvertibleErrorCode(),
                                            "expected a function type"));
#endif
                row["kind"] = "function";
                row["params"] = valueTypes(sig.Params);
                row["results"] = valueTypes(sig.Returns);
                break;
            }
            case wasm::WASM_EXTERNAL_MEMORY:
                memory64 |=
                    (entry.Memory.Flags & wasm::WASM_LIMITS_FLAG_IS_64) != 0;
                row["kind"] = "memory";
                break;
            case wasm::WASM_EXTERNAL_TABLE:
                row["kind"] = "table";
                break;
            case wasm::WASM_EXTERNAL_GLOBAL:
                row["kind"] = "global";
                break;
            case wasm::WASM_EXTERNAL_TAG:
                row["kind"] = "tag";
                break;
            default:
                check(createStringError(inconvertibleErrorCode(),
                                        "unknown import kind"));
        }
        imports.push_back(std::move(row));
    }
    return json::Object{ { "version", 1 },
                         { "imports", std::move(imports) },
                         { "memory64", memory64 } };
}
