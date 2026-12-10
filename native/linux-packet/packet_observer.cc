// Linux recv-only OLPush observer.
//
// The Linux wrapper exposes one receive function whose object layout was
// measured from MoeHoo/the reference implementation and verified against the 3.2.34 wrapper:
//
//   packet + 0x00  std::string  command  (inline: tag>>1 at +1, heap: ptr at +0x10)
//   packet + 0x18  uint64       sequence
//   packet + 0x20  std::string  uin
//   packet + 0x38  vector       body     (begin at +0, end at +8)
//
// The function itself starts at a fixed RVA. Its first 23 bytes end on an
// instruction boundary, so they can be copied verbatim into a trampoline and
// replaced by an absolute jump. This mirrors the Windows recv-only observer
// without using funchook or a disassembler.

#include <node_api.h>
#include <dlfcn.h>
#include <link.h>
#include <sys/mman.h>
#include <unistd.h>
#include <fcntl.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <mutex>
#include <string>

namespace {

constexpr size_t kPrologue = 23;
constexpr size_t kMaxBody = 256 * 1024;
constexpr const char* kCommand = "trpc.msg.olpush.OlPushService.MsgPush";

using PacketFn = void (*)(void*, void**, unsigned int);

PacketFn g_original = nullptr;
void* g_target = nullptr;
int g_fd = -1;
int g_debugFd = -1;
std::mutex g_writeLock;
bool g_started = false;
unsigned long g_rva = 0;
unsigned long g_base = 0;

struct WrapperInfo {
  unsigned long base = 0;
  bool found = false;
};

int find_wrapper(struct dl_phdr_info* info, size_t, void* data) {
  if (!info || !info->dlpi_name || !*info->dlpi_name) return 0;
  if (!strstr(info->dlpi_name, "wrapper.node")) return 0;
  auto* out = static_cast<WrapperInfo*>(data);
  out->base = static_cast<unsigned long>(info->dlpi_addr);
  out->found = true;
  return 1;
}

bool read_string(const uint8_t* obj, char* out, size_t cap, size_t* length) {
  if (!obj || !out || cap == 0) return false;
  const uint8_t tag = obj[0];
  const char* data = nullptr;
  size_t n = 0;
  if ((tag & 1) == 0) {
    n = static_cast<size_t>(tag >> 1);
    if (n >= 23) return false;
    data = reinterpret_cast<const char*>(obj + 1);
  } else {
    memcpy(&n, obj + 8, sizeof(n));
    uint64_t ptr = 0;
    memcpy(&ptr, obj + 16, sizeof(ptr));
    data = reinterpret_cast<const char*>(ptr);
  }
  if (!data || n >= cap) return false;
  memcpy(out, data, n);
  out[n] = 0;
  if (length) *length = n;
  return true;
}

void append_hex(std::string& out, const uint8_t* data, size_t size) {
  static const char* digits = "0123456789abcdef";
  out.reserve(out.size() + size * 2);
  for (size_t i = 0; i < size; ++i) {
    out.push_back(digits[data[i] >> 4]);
    out.push_back(digits[data[i] & 15]);
  }
}

void write_all(const char* data, size_t size) {
  while (size > 0) {
    ssize_t n = ::write(g_fd, data, size);
    if (n <= 0) return;
    data += n;
    size -= static_cast<size_t>(n);
  }
}

void capture(void** packetPtr) {
  if (!packetPtr) return;
  uint8_t* packet = nullptr;
  memcpy(&packet, packetPtr, sizeof(packet));
  if (!packet) return;

  char uin[24] = {};
  size_t uinLen = 0;
  if (!read_string(packet, uin, sizeof(uin), &uinLen) || uinLen == 0 || uin[0] == '0') return;
  char command[96] = {};
  size_t commandLen = 0;
  if (!read_string(packet + 0x20, command, sizeof(command), &commandLen)) return;
  if (g_debugFd >= 0) {
    char dbg[256];
    int n = snprintf(dbg, sizeof(dbg), "uin=%.*s cmd=%.*s len=%zu\n",
                     static_cast<int>(uinLen), uin,
                     static_cast<int>(commandLen), command, commandLen);
    if (n > 0) ::write(g_debugFd, dbg, static_cast<size_t>(n));
  }
  if (commandLen != strlen(kCommand) || memcmp(command, kCommand, commandLen) != 0) return;
  for (size_t i = 0; i < uinLen; ++i) {
    if (uin[i] < '0' || uin[i] > '9') return;
  }

  uint64_t seq64 = 0;
  memcpy(&seq64, packet + 0x18, sizeof(seq64));
  uint32_t seq = static_cast<uint32_t>(seq64);

  uint64_t vector = 0;
  memcpy(&vector, packet + 0x38, sizeof(vector));
  if (!vector) return;
  uint64_t begin = 0, end = 0;
  memcpy(&begin, reinterpret_cast<const void*>(vector), sizeof(begin));
  memcpy(&end, reinterpret_cast<const void*>(vector + 8), sizeof(end));
  if (!begin || end <= begin || end - begin > kMaxBody) return;
  const size_t size = static_cast<size_t>(end - begin);

  std::string line;
  line.reserve(160 + size * 2);
  line.append("{\"type\":\"packet\",\"time\":");
  char stamp[32];
  snprintf(stamp, sizeof(stamp), "%lld", static_cast<long long>(time(nullptr)));
  line.append(stamp);
  line.append(",\"cmd\":\"");
  line.append(kCommand);
  line.append("\",\"uin\":\"");
  line.append(uin, uinLen);
  line.append("\",\"seq\":");
  snprintf(stamp, sizeof(stamp), "%u", seq);
  line.append(stamp);
  line.append(",\"byte_length\":");
  snprintf(stamp, sizeof(stamp), "%zu", size);
  line.append(stamp);
  line.append(",\"body_hex\":\"");
  append_hex(line, reinterpret_cast<const uint8_t*>(begin), size);
  line.append("\"}\n");

  {
    std::lock_guard<std::mutex> guard(g_writeLock);
    if (g_fd >= 0) write_all(line.data(), line.size());
  }
}

void recv_hook(void* self, void** packetPtr, unsigned int flags) {
  capture(packetPtr);
  if (g_original) g_original(self, packetPtr, flags);
}

bool install_hook(unsigned long rva, const std::string& path) {
  if (g_started) return true;
  if (rva == 0) return false;

  WrapperInfo info;
  dl_iterate_phdr(find_wrapper, &info);
  if (!info.found) return false;
  g_base = info.base;
  g_rva = rva;
  g_target = reinterpret_cast<void*>(info.base + rva);

  const uint8_t* target = static_cast<const uint8_t*>(g_target);
  // 55 41 57 41 56 41 55 41 54 53 48 81 ec ... (23 bytes through cmp [rsi],0)
  if (!(target[0] == 0x55 && target[1] == 0x41 && target[10] == 0x48 && target[11] == 0x81)) {
    return false;
  }

  g_fd = ::open(path.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
  if (g_fd < 0) return false;
  if (getenv("QSICK_PACKET_DEBUG")) {
    g_debugFd = ::open("/tmp/qsick-packet-debug.log",
                       O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0600);
  }

  long page = sysconf(_SC_PAGESIZE);
  void* trampoline = mmap(nullptr, static_cast<size_t>(page),
                          PROT_READ | PROT_WRITE | PROT_EXEC,
                          MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (trampoline == MAP_FAILED) {
    ::close(g_fd);
    g_fd = -1;
    return false;
  }
  uint8_t* code = static_cast<uint8_t*>(trampoline);
  memcpy(code, target, kPrologue);
  // jmp qword ptr [rip+0]; <target+23>
  code[kPrologue + 0] = 0xFF;
  code[kPrologue + 1] = 0x25;
  code[kPrologue + 2] = 0x00;
  code[kPrologue + 3] = 0x00;
  code[kPrologue + 4] = 0x00;
  code[kPrologue + 5] = 0x00;
  uint64_t resume = reinterpret_cast<uint64_t>(target + kPrologue);
  memcpy(code + kPrologue + 6, &resume, sizeof(resume));
  __builtin___clear_cache(reinterpret_cast<char*>(code), reinterpret_cast<char*>(code + kPrologue + 14));
  g_original = reinterpret_cast<PacketFn>(trampoline);

  uintptr_t pageStart = reinterpret_cast<uintptr_t>(g_target) & ~(static_cast<uintptr_t>(page) - 1);
  if (mprotect(reinterpret_cast<void*>(pageStart), static_cast<size_t>(page),
               PROT_READ | PROT_WRITE | PROT_EXEC) != 0) {
    ::close(g_fd);
    g_fd = -1;
    return false;
  }
  uint8_t patch[12] = {0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xE0};
  uint64_t hook = reinterpret_cast<uint64_t>(&recv_hook);
  memcpy(patch + 2, &hook, sizeof(hook));
  memcpy(const_cast<uint8_t*>(target), patch, sizeof(patch));
  __builtin___clear_cache(const_cast<char*>(reinterpret_cast<const char*>(target)),
                          const_cast<char*>(reinterpret_cast<const char*>(target) + sizeof(patch)));
  g_started = true;
  return true;
}

napi_value Start(napi_env env, napi_callback_info info) {
  size_t argc = 2;
  napi_value argv[2] = {};
  napi_get_cb_info(env, info, &argc, argv, nullptr, nullptr);
  if (argc < 2) {
    napi_throw_type_error(env, nullptr, "startPacketObserver(recvRvaHex, path)");
    return nullptr;
  }
  char rvaText[64] = {};
  char path[4096] = {};
  size_t rvaLen = 0, pathLen = 0;
  if (napi_get_value_string_utf8(env, argv[0], rvaText, sizeof(rvaText), &rvaLen) != napi_ok ||
      napi_get_value_string_utf8(env, argv[1], path, sizeof(path), &pathLen) != napi_ok) {
    napi_throw_type_error(env, nullptr, "recvRvaHex and path must be strings");
    return nullptr;
  }
  char* end = nullptr;
  unsigned long rva = strtoul(rvaText, &end, 16);
  if (!end || *end != 0 || rva == 0) {
    napi_throw_type_error(env, nullptr, "recvRvaHex is not a hexadecimal RVA");
    return nullptr;
  }
  const bool ok = install_hook(rva, path);
  napi_value result;
  napi_get_boolean(env, ok, &result);
  return result;
}

napi_value Status(napi_env env, napi_callback_info) {
  napi_value result;
  napi_create_object(env, &result);
  napi_value started, rva, base, target;
  napi_get_boolean(env, g_started, &started);
  napi_create_double(env, static_cast<double>(g_rva), &rva);
  napi_create_double(env, static_cast<double>(g_base), &base);
  napi_create_double(env, static_cast<double>(reinterpret_cast<uintptr_t>(g_target)), &target);
  napi_set_named_property(env, result, "started", started);
  napi_set_named_property(env, result, "rva", rva);
  napi_set_named_property(env, result, "base", base);
  napi_set_named_property(env, result, "target", target);
  return result;
}

napi_value Init(napi_env env, napi_value exports) {
  napi_value start, status;
  napi_create_function(env, "startPacketObserver", NAPI_AUTO_LENGTH, Start, nullptr, &start);
  napi_create_function(env, "packetObserverStatus", NAPI_AUTO_LENGTH, Status, nullptr, &status);
  napi_set_named_property(env, exports, "startPacketObserver", start);
  napi_set_named_property(env, exports, "packetObserverStatus", status);
  return exports;
}

}  // namespace

NAPI_MODULE(NODE_GYP_MODULE_NAME, Init)
