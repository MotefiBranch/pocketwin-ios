#include "JITHelper.h"

#include <os/proc.h>
#include <unistd.h>
#include <sys/types.h>

#define CS_OPS_STATUS 0
#define CS_DEBUGGED 0x10000000

extern int csops(pid_t pid, unsigned int ops, void *useraddr, size_t usersize);

uint64_t pocketwin_available_memory(void) {
    return (uint64_t)os_proc_available_memory();
}

uint32_t pocketwin_get_cs_flags(void) {
    uint32_t flags = 0;
    if (csops(getpid(), CS_OPS_STATUS, &flags, sizeof(flags)) != 0) {
        return 0;
    }
    return flags;
}

bool pocketwin_is_jit_enabled(void) {
#if TARGET_OS_SIMULATOR
    return true;
#else
    return (pocketwin_get_cs_flags() & CS_DEBUGGED) != 0;
#endif
}
