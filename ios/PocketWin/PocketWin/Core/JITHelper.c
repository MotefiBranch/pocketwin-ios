#include "JITHelper.h"

#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <os/proc.h>
#include <unistd.h>
#include <sys/types.h>

#define CS_OPS_STATUS 0
#define CS_DEBUGGED 0x10000000

extern int csops(pid_t pid, unsigned int ops, void *useraddr, size_t usersize);

uint64_t pocketwin_available_memory(void) {
    return (uint64_t)os_proc_available_memory();
}

typedef void *(*pw_sectask_create_fn)(CFAllocatorRef);
typedef CFTypeRef (*pw_sectask_copy_fn)(void *, CFStringRef, CFErrorRef *);

static bool pocketwin_entitlement_bool(const char *key) {
    static pw_sectask_create_fn create_fn;
    static pw_sectask_copy_fn copy_fn;
    static bool resolved = false;

    if (!resolved) {
        resolved = true;
        create_fn = (pw_sectask_create_fn)dlsym(RTLD_DEFAULT, "SecTaskCreateFromSelf");
        copy_fn = (pw_sectask_copy_fn)dlsym(RTLD_DEFAULT, "SecTaskCopyValueForEntitlement");
    }
    if (!create_fn || !copy_fn) {
        return false;
    }

    void *task = create_fn(kCFAllocatorDefault);
    if (!task) {
        return false;
    }

    CFStringRef cf_key = CFStringCreateWithCString(kCFAllocatorDefault, key, kCFStringEncodingUTF8);
    if (!cf_key) {
        CFRelease(task);
        return false;
    }

    CFTypeRef value = copy_fn(task, cf_key, NULL);
    CFRelease(cf_key);
    CFRelease(task);

    bool result = false;
    if (value) {
        if (CFGetTypeID(value) == CFBooleanGetTypeID()) {
            result = CFBooleanGetValue((CFBooleanRef)value);
        }
        CFRelease(value);
    }
    return result;
}

bool pocketwin_has_get_task_allow(void) {
    return pocketwin_entitlement_bool("get-task-allow");
}

bool pocketwin_has_dynamic_codesigning(void) {
    return pocketwin_entitlement_bool("dynamic-codesigning");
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
