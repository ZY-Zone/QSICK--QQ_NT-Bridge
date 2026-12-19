/*
 * QSICK Linux inithook: the Linux counterpart of qsick-pipe's inithook.node.
 *
 * The Windows addon was reverse-engineered rather than reusing the reference implementation's binary.
 * This file keeps the same contract: initHook(send_rva_hex, recv_rva_hex)
 * patches wrapper.node's NAPI argument converter and async completion callback,
 * so a Buffer passed to sendSsoCmdReqByContend survives as raw bytes and a
 * binary SSO reply reaches JS as `rspbuffer`.
 *
 * The RVAs come from offsets.json at runtime; nothing QQ-build-specific is
 * compiled into this module. The only build-specific knowledge here is the
 * instruction boundary of the two entry prologues, used to build a trampoline.
 */
#include <node_api.h>

#include <dlfcn.h>
#include <link.h>
#include <sys/mman.h>
#include <unistd.h>

#include <cstdint>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>

namespace {

constexpr size_t kSendPrologue = 18;
constexpr size_t kRecvPrologue = 18;

// The Linux x86_64 prologues observed in wrapper.node 3.2.32-52194 and
// 3.2.34-53644. If a different build is supplied, initHook refuses instead of
// patching blindly.
constexpr uint8_t kSendHead[] = {
    0x41, 0x57, 0x41, 0x56, 0x53, 0x48, 0x83, 0xec, 0x30,
    0x49, 0x89, 0xd7, 0x49, 0x89, 0xf6, 0x48, 0x89, 0xfb,
};
constexpr uint8_t kRecvHead[] = {
    0x41, 0x57, 0x41, 0x56, 0x53, 0x48, 0x83, 0xec, 0x30,
    0x4c, 0x8b, 0x7f, 0x10, 0x49, 0x83, 0x7f, 0x20, 0x00,
};

bool g_verbose = false;
std::mutex g_init_mutex;
bool g_installed = false;

using SendFn = void* (*)(void*, napi_env, napi_value);
SendFn g_original_send = nullptr;
void* g_send_target = nullptr;
void* g_recv_target = nullptr;

void Log(const char* fmt, ...) {
    if (!g_verbose && !std::getenv("QSICK_HOOK_DEBUG")) return;
    FILE* file = std::fopen("/tmp/qsick-inithook.log", "a");
    if (!file) return;
    va_list args;
    va_start(args, fmt);
    std::vfprintf(file, fmt, args);
    va_end(args);
    std::fputc('\n', file);
    std::fclose(file);
}

struct ModuleBase {
    uintptr_t value = 0;
};

int FindModule(struct dl_phdr_info* info, size_t, void* data) {
    auto* result = static_cast<ModuleBase*>(data);
    if (info->dlpi_name && std::strstr(info->dlpi_name, "wrapper.node")) {
        result->value = static_cast<uintptr_t>(info->dlpi_addr);
        return 1;
    }
    return 0;
}

uintptr_t WrapperBase() {
    ModuleBase found;
    dl_iterate_phdr(FindModule, &found);
    if (found.value) return found.value;

    // dl_iterate_phdr normally sees it. RTLD_NOLOAD is a fallback for a module
    // opened under a full path that the search above missed.
    void* handle = dlopen("wrapper.node", RTLD_NOLOAD | RTLD_LAZY);
    if (!handle) return 0;
    struct link_map* map = nullptr;
    if (dlinfo(handle, RTLD_DI_LINKMAP, &map) != 0 || !map) return 0;
    return static_cast<uintptr_t>(map->l_addr);
}

bool ParseHex(const char* text, uintptr_t* out) {
    if (!text || !*text) return false;
    char* end = nullptr;
    unsigned long long value = std::strtoull(text, &end, 16);
    if (!end || *end) return false;
    *out = static_cast<uintptr_t>(value);
    return true;
}

size_t PageSize() {
    static const size_t size = static_cast<size_t>(sysconf(_SC_PAGESIZE));
    return size;
}

void WriteAbsoluteJump(void* at, const void* destination) {
    auto* code = static_cast<uint8_t*>(at);
    code[0] = 0x48;
    code[1] = 0xB8;
    std::memcpy(code + 2, &destination, sizeof(destination));
    code[10] = 0xFF;
    code[11] = 0xE0;
}

bool MakeWritable(void* address, size_t length) {
    const uintptr_t page = PageSize();
    const uintptr_t start = reinterpret_cast<uintptr_t>(address) & ~(page - 1);
    const uintptr_t end = (reinterpret_cast<uintptr_t>(address) + length + page - 1) & ~(page - 1);
    return mprotect(reinterpret_cast<void*>(start), end - start,
                    PROT_READ | PROT_WRITE | PROT_EXEC) == 0;
}

void* AllocateTrampoline() {
    void* memory = mmap(nullptr, PageSize(), PROT_READ | PROT_WRITE | PROT_EXEC,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    return memory == MAP_FAILED ? nullptr : memory;
}

bool InstallHook(void* target, const uint8_t* expected, size_t prologue,
                 void* replacement, void** trampoline_out, const char* name) {
    if (std::memcmp(target, expected, prologue) != 0) {
        const auto* actual = static_cast<const uint8_t*>(target);
        char bytes[3 * 32 + 1] = {0};
        for (size_t i = 0; i < prologue && i < 32; ++i) {
            std::snprintf(bytes + i * 3, 4, "%02x ", actual[i]);
        }
        Log("%s prologue mismatch at %p: %s", name, target, bytes);
        return false;
    }
    void* trampoline = AllocateTrampoline();
    if (!trampoline) return false;

    std::memcpy(trampoline, target, prologue);
    WriteAbsoluteJump(static_cast<uint8_t*>(trampoline) + prologue,
                      static_cast<uint8_t*>(target) + prologue);
    if (!MakeWritable(target, prologue + 16)) {
        munmap(trampoline, PageSize());
        return false;
    }
    WriteAbsoluteJump(target, replacement);
    __builtin___clear_cache(static_cast<char*>(target),
                             static_cast<char*>(target) + prologue + 16);
    *trampoline_out = trampoline;
    Log("%s installed: target=%p trampoline=%p", name, target, trampoline);
    return true;
}

// Linux libc++ string layout used by wrapper.node's InternalString:
//   bit 0 of byte 0: 1 = heap, 0 = small string (length = byte0 >> 1)
//   heap: length at +8, data at +0x10
//   small: data starts at +1
struct StringView {
    const uint8_t* data = nullptr;
    size_t length = 0;
};

StringView ViewString(const void* address) {
    const auto* base = static_cast<const uint8_t*>(address);
    if (!base) return {};
    if (base[0] & 1) {
        return {*reinterpret_cast<const uint8_t* const*>(base + 0x10),
                *reinterpret_cast<const uint64_t*>(base + 0x08)};
    }
    return {base + 1, static_cast<size_t>(base[0] >> 1)};
}

void BuildString(void* destination, const void* data, size_t length) {
    auto* out = static_cast<uint8_t*>(destination);
    const auto* bytes = static_cast<const uint8_t*>(data);
    if (length <= 0x16) {
        out[0] = static_cast<uint8_t>(length << 1);
        if (length) std::memcpy(out + 1, bytes, length);
        out[1 + length] = 0;
        return;
    }
    const size_t capacity = (length + 0x10) & ~static_cast<size_t>(0xf);
    auto* heap = static_cast<uint8_t*>(std::malloc(capacity));
    if (!heap) {
        out[0] = 0;
        return;
    }
    std::memcpy(heap, bytes, length);
    heap[length] = 0;
    *reinterpret_cast<uint64_t*>(out) = capacity | 1;
    *reinterpret_cast<uint64_t*>(out + 0x08) = length;
    *reinterpret_cast<void**>(out + 0x10) = heap;
}

// Linux replacement for the NAPI value -> InternalString converter. A Buffer
// becomes raw bytes; every other NAPI type goes through the original function.
void* HookSend(void* result, napi_env env, napi_value value) {
    bool is_buffer = false;
    if (napi_is_buffer(env, value, &is_buffer) == napi_ok && is_buffer) {
        void* data = nullptr;
        size_t length = 0;
        if (napi_get_buffer_info(env, value, &data, &length) == napi_ok) {
            if (std::getenv("QSICK_HOOK_DEBUG")) {
                Log("send buffer len=%zu", length);
            }
            BuildString(result, data, length);
            return result;
        }
    }
    return g_original_send ? g_original_send(result, env, value) : result;
}

napi_value StringValue(napi_env env, StringView view) {
    napi_value value = nullptr;
    if (!view.data) return nullptr;
    if (napi_create_string_utf8(env, reinterpret_cast<const char*>(view.data), view.length, &value) != napi_ok) {
        return nullptr;
    }
    return value;
}

napi_value BufferValue(napi_env env, StringView view) {
    napi_value value = nullptr;
    const void* data = view.data ? static_cast<const void*>(view.data) : static_cast<const void*>("");
    if (napi_create_buffer_copy(env, view.length, data, nullptr, &value) != napi_ok) {
        return nullptr;
    }
    return value;
}

// Linux replacement for the async completion callback. The original wrapper
// function builds {result, errMsg, rsp}; this version additionally exposes the
// raw reply bytes as `rspbuffer`, which is what QSICK's binary OIDB path reads.
void HookRecv(void* result) {
    auto* base = static_cast<uint8_t*>(result);
    if (!base) return;

    auto* request = *reinterpret_cast<uint8_t**>(base + 0x10);
    if (!request) return;
    auto* deferred = *reinterpret_cast<napi_deferred*>(request + 0x20);
    auto* env = *reinterpret_cast<napi_env*>(request + 0x18);
    if (!deferred || !env) return;

    napi_handle_scope scope = nullptr;
    napi_open_handle_scope(env, &scope);
    napi_value object = nullptr;
    if (napi_create_object(env, &object) == napi_ok) {
        napi_value value = nullptr;
        if (napi_create_int32(env, *reinterpret_cast<int32_t*>(base + 0x18), &value) == napi_ok) {
            napi_set_named_property(env, object, "result", value);
        }

        StringView err = ViewString(base + 0x20);
        if (napi_value text = StringValue(env, err)) {
            napi_set_named_property(env, object, "errMsg", text);
        }

        StringView rsp = ViewString(base + 0x38);
        if (napi_value text = StringValue(env, rsp)) {
            napi_set_named_property(env, object, "rsp", text);
        }
        if (napi_value buffer = BufferValue(env, rsp)) {
            napi_set_named_property(env, object, "rspbuffer", buffer);
        }
        if (std::getenv("QSICK_HOOK_DEBUG")) {
            Log("recv rsp len=%zu", rsp.length);
        }
        napi_resolve_deferred(env, deferred, object);
    }
    if (scope) napi_close_handle_scope(env, scope);
}

napi_value InitHook(napi_env env, napi_callback_info info) {
    // The shared JS caller passes the Windows allocator pattern as a third
    // argument. Linux's converter uses the fixed libc++/malloc layout below
    // and does not need a scan, but accepting the argument keeps one call
    // shape for both platforms.
    size_t argc = 3;
    napi_value argv[3] = {nullptr, nullptr, nullptr};
    if (napi_get_cb_info(env, info, &argc, argv, nullptr, nullptr) != napi_ok || argc < 2) {
        napi_throw_error(env, nullptr, "initHook needs send_rva and recv_rva");
        return nullptr;
    }

    char send_text[64] = {0};
    char recv_text[64] = {0};
    size_t send_length = 0;
    size_t recv_length = 0;
    if (napi_get_value_string_utf8(env, argv[0], send_text, sizeof(send_text), &send_length) != napi_ok ||
        napi_get_value_string_utf8(env, argv[1], recv_text, sizeof(recv_text), &recv_length) != napi_ok) {
        napi_throw_error(env, nullptr, "initHook arguments must be hex strings");
        return nullptr;
    }

    uintptr_t send_rva = 0;
    uintptr_t recv_rva = 0;
    if (!ParseHex(send_text, &send_rva) || !ParseHex(recv_text, &recv_rva)) {
        napi_throw_error(env, nullptr, "initHook arguments must be hex strings");
        return nullptr;
    }

    std::lock_guard<std::mutex> guard(g_init_mutex);
    if (g_installed) {
        napi_throw_error(env, nullptr, "inithook is already initialized");
        return nullptr;
    }

    const uintptr_t base = WrapperBase();
    if (!base) {
        napi_throw_error(env, nullptr, "wrapper.node is not loaded");
        return nullptr;
    }
    g_send_target = reinterpret_cast<void*>(base + send_rva);
    g_recv_target = reinterpret_cast<void*>(base + recv_rva);
    Log("base=%p send=%p recv=%p", reinterpret_cast<void*>(base), g_send_target, g_recv_target);

    void* send_trampoline = nullptr;
    if (!InstallHook(g_send_target, kSendHead, kSendPrologue,
                     reinterpret_cast<void*>(&HookSend), &send_trampoline, "send")) {
        napi_throw_error(env, nullptr, "Failed to initialize send hook");
        return nullptr;
    }
    g_original_send = reinterpret_cast<SendFn>(send_trampoline);

    void* recv_trampoline = nullptr;
    if (!InstallHook(g_recv_target, kRecvHead, kRecvPrologue,
                     reinterpret_cast<void*>(&HookRecv), &recv_trampoline, "recv")) {
        napi_throw_error(env, nullptr, "Failed to initialize recv hook");
        return nullptr;
    }
    (void)recv_trampoline;
    g_installed = true;

    napi_value value = nullptr;
    napi_get_boolean(env, true, &value);
    return value;
}

napi_value SetVerbose(napi_env env, napi_callback_info info) {
    size_t argc = 1;
    napi_value argv[1] = {nullptr};
    bool enabled = false;
    if (napi_get_cb_info(env, info, &argc, argv, nullptr, nullptr) == napi_ok && argc) {
        napi_get_value_bool(env, argv[0], &enabled);
    }
    g_verbose = enabled;
    return nullptr;
}

napi_value EnableAllBypasses(napi_env env, napi_callback_info) {
    napi_value value = nullptr;
    napi_get_boolean(env, true, &value);
    return value;
}

// Diagnostics used by the local probe. It exercises the patched converter with
// a real Buffer and the completion callback with the same field layout wrapper
// uses, without needing a logged-in QQ session.
napi_value SelfTest(napi_env env, napi_callback_info) {
    if (!g_installed || !g_send_target) {
        napi_throw_error(env, nullptr, "inithook is not installed");
        return nullptr;
    }
    const uint8_t raw[] = {0x00, 0x01, 0x7f, 0x80, 0xfe, 0xff, 'Q', 'S'};
    napi_value buffer = nullptr;
    if (napi_create_buffer_copy(env, sizeof(raw), raw, nullptr, &buffer) != napi_ok) {
        napi_throw_error(env, nullptr, "self-test buffer creation failed");
        return nullptr;
    }
    uint8_t converted[64] = {0};
    auto convert = reinterpret_cast<void (*)(void*, napi_env, napi_value)>(g_send_target);
    convert(converted, env, buffer);
    StringView view = ViewString(converted);
    const bool send_ok = view.length == sizeof(raw) && view.data &&
                         std::memcmp(view.data, raw, sizeof(raw)) == 0;
    if ((converted[0] & 1) && *reinterpret_cast<void**>(converted + 0x10)) {
        std::free(*reinterpret_cast<void**>(converted + 0x10));
    }

    napi_value text = nullptr;
    uint8_t text_out[64] = {0};
    bool text_ok = false;
    if (napi_create_string_utf8(env, "abc", 3, &text) == napi_ok) {
        convert(text_out, env, text);
        StringView text_view = ViewString(text_out);
        text_ok = text_view.length == 3 && text_view.data &&
                  std::memcmp(text_view.data, "abc", 3) == 0;
        if ((text_out[0] & 1) && *reinterpret_cast<void**>(text_out + 0x10)) {
            std::free(*reinterpret_cast<void**>(text_out + 0x10));
        }
    }

    uint8_t request[0x28] = {0};
    uint8_t result[0x80] = {0};
    napi_value promise = nullptr;
    napi_deferred deferred = nullptr;
    if (napi_create_promise(env, &deferred, &promise) != napi_ok) {
        napi_throw_error(env, nullptr, "self-test promise creation failed");
        return nullptr;
    }
    *reinterpret_cast<napi_env*>(request + 0x18) = env;
    *reinterpret_cast<napi_deferred*>(request + 0x20) = deferred;
    *reinterpret_cast<void**>(result + 0x10) = request;
    *reinterpret_cast<int32_t*>(result + 0x18) = 7;
    BuildString(result + 0x20, "ok", 2);
    BuildString(result + 0x38, raw, sizeof(raw));
    HookRecv(result);
    if ((result[0x20] & 1) && *reinterpret_cast<void**>(result + 0x28)) {
        std::free(*reinterpret_cast<void**>(result + 0x28));
    }
    if ((result[0x38] & 1) && *reinterpret_cast<void**>(result + 0x40)) {
        std::free(*reinterpret_cast<void**>(result + 0x40));
    }

    napi_value value = nullptr;
    napi_get_boolean(env, send_ok && text_ok, &value);
    return value;
}

napi_value Register(napi_env env, napi_value exports) {
    napi_property_descriptor properties[] = {
        {"initHook", nullptr, InitHook, nullptr, nullptr, nullptr, napi_default, nullptr},
        {"setVerbose", nullptr, SetVerbose, nullptr, nullptr, nullptr, napi_default, nullptr},
        {"enableAllBypasses", nullptr, EnableAllBypasses, nullptr, nullptr, nullptr, napi_default, nullptr},
        {"selfTest", nullptr, SelfTest, nullptr, nullptr, nullptr, napi_default, nullptr},
    };
    napi_define_properties(env, exports, sizeof(properties) / sizeof(properties[0]), properties);
    return exports;
}

}  // namespace

extern "C" __attribute__((visibility("default"))) napi_value napi_register_module_v1(
    napi_env env, napi_value exports) {
    return Register(env, exports);
}

extern "C" __attribute__((visibility("default"))) int node_api_module_get_api_version_v1() {
    return NAPI_VERSION;
}
