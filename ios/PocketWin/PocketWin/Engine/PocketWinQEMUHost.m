#import "PocketWinQEMUHost.h"

#import <dlfcn.h>
#import <fcntl.h>
#import <limits.h>
#import <pthread.h>
#import <stdio.h>
#import <stdlib.h>
#import <unistd.h>

// QEMU's error_report()/warn_report() write to stderr, which on iOS is discarded.
// Redirect fd 2 into Documents/qemu-stderr.log for the lifetime of qemu_init so
// option/init rejections ("Invalid parameter ...", spice errors) are readable.
static int pw_redirect_stderr(NSArray<NSString *> *argv) {
    NSString *docs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES).firstObject;
    if (docs.length == 0) return -1;
    NSString *logPath = [docs stringByAppendingPathComponent:@"qemu-stderr.log"];
    int fd = open(logPath.fileSystemRepresentation, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return -1;
    int saved = dup(STDERR_FILENO);
    if (saved >= 0) {
        dup2(fd, STDERR_FILENO);
        dprintf(STDERR_FILENO, "argv:");
        for (NSString *a in argv) dprintf(STDERR_FILENO, " %s", a.UTF8String);
        dprintf(STDERR_FILENO, "\n");
    }
    close(fd);
    setvbuf(stderr, NULL, _IONBF, 0);
    return saved;
}

static void pw_restore_stderr(int saved) {
    if (saved >= 0) {
        dup2(saved, STDERR_FILENO);
        close(saved);
    }
}

typedef int (*pw_qemu_init_fn)(int, const char * _Nonnull [], const char * _Nonnull []);

// QEMU's exit() path leaves globals dirty (qemu_cleanup never runs), and a second
// qemu_init in the same process aborts in qemu_add_drive_opts(). One VM per
// app launch; after that the user must relaunch PocketWin.
static BOOL pw_qemu_started_once = NO;
typedef void (*pw_qemu_main_loop_fn)(void);
typedef void (*pw_qemu_cleanup_fn)(void);

@interface PocketWinQEMUHost ()
@property (nonatomic, readwrite) BOOL isRunning;
@end

@implementation PocketWinQEMUHost {
    void *_dlHandle;
    pw_qemu_init_fn _qemuInit;
    pw_qemu_main_loop_fn _qemuMainLoop;
    pw_qemu_cleanup_fn _qemuCleanup;
    pthread_t _qemuThread;
    dispatch_semaphore_t _doneSem;
    NSArray<NSString *> *_argv;
    NSDictionary<NSString *, NSString *> *_env;
    int _exitStatus;
    BOOL _fatalExit;
}

static void *pw_qemu_thread_entry(void *ctx) {
    PocketWinQEMUHost *self = (__bridge_transfer PocketWinQEMUHost *)ctx;

    NSMutableArray<NSString *> *envPairs = [NSMutableArray arrayWithCapacity:self->_env.count];
    [self->_env enumerateKeysAndObjectsUsingBlock:^(NSString *key, NSString *val, BOOL *stop) {
        setenv(key.UTF8String, val.UTF8String, 1);
        [envPairs addObject:[NSString stringWithFormat:@"%@=%@", key, val]];
    }];
    setenv("TMPDIR", NSTemporaryDirectory().UTF8String, 1);

    NSUInteger envc = envPairs.count;
    const char **envp = calloc(envc + 1, sizeof(char *));
    for (NSUInteger i = 0; i < envc; i++) {
        envp[i] = envPairs[i].UTF8String;
    }

    int argc = (int)self->_argv.count + 1;
    const char **argv = calloc((size_t)argc, sizeof(char *));
    argv[0] = "qemu-x86_64-softmmu";
    for (int i = 0; i < (int)self->_argv.count; i++) {
        argv[i + 1] = self->_argv[i].UTF8String;
    }

    // -spice/-qmp unix sockets are passed as bare filenames because the absolute
    // iOS container path exceeds sun_path; bind them from the app's tmp dir.
    char cwdBuf[PATH_MAX];
    const char *oldCwd = getcwd(cwdBuf, sizeof(cwdBuf));
    chdir(NSTemporaryDirectory().fileSystemRepresentation);
    int savedErr = pw_redirect_stderr(self->_argv);
    int initRet = self->_qemuInit(argc, argv, envp);
    if (initRet == 0) {
        self->_qemuMainLoop();
        self->_qemuCleanup();
    }
    self->_exitStatus = initRet;
    if (oldCwd) chdir(oldCwd);
    pw_restore_stderr(savedErr);

    free(argv);
    free(envp);
    dispatch_semaphore_signal(self->_doneSem);
    return NULL;
}

- (void)startWithArguments:(NSArray<NSString *> *)arguments
               environment:(NSDictionary<NSString *, NSString *> *)environment
                    onExit:(PocketWinQEMUExitHandler)onExit
                completion:(void (^)(NSError * _Nullable))completion {
    if (self.isRunning) {
        NSError *err = [NSError errorWithDomain:@"com.pocketwin.qemu" code:1 userInfo:@{NSLocalizedDescriptionKey: @"QEMU is already running."}];
        completion(err);
        return;
    }

    if (pw_qemu_started_once) {
        NSError *err = [NSError errorWithDomain:@"com.pocketwin.qemu" code:6 userInfo:@{NSLocalizedDescriptionKey: @"QEMU already ran in this app session. Close and reopen PocketWin to start the VM again."}];
        completion(err);
        return;
    }

    NSURL *frameworksURL = [NSBundle.mainBundle.bundleURL URLByAppendingPathComponent:@"Frameworks" isDirectory:YES];
    NSURL *qemuBin = [frameworksURL URLByAppendingPathComponent:@"qemu-x86_64-softmmu.framework/qemu-x86_64-softmmu" isDirectory:NO];

    if (![NSFileManager.defaultManager fileExistsAtPath:qemuBin.path]) {
        NSError *err = [NSError errorWithDomain:@"com.pocketwin.qemu" code:2 userInfo:@{NSLocalizedDescriptionKey: [NSString stringWithFormat:@"Missing %@", qemuBin.path]}];
        completion(err);
        return;
    }

    _dlHandle = dlopen(qemuBin.path.UTF8String, RTLD_LOCAL);
    if (!_dlHandle) {
        const char *dlErr = dlerror();
        NSString *msg = dlErr ? [NSString stringWithUTF8String:dlErr] : @"dlopen failed";
        completion([NSError errorWithDomain:@"com.pocketwin.qemu" code:3 userInfo:@{NSLocalizedDescriptionKey: msg}]);
        return;
    }

    _qemuInit = (pw_qemu_init_fn)dlsym(_dlHandle, "qemu_init");
    _qemuMainLoop = (pw_qemu_main_loop_fn)dlsym(_dlHandle, "qemu_main_loop");
    _qemuCleanup = (pw_qemu_cleanup_fn)dlsym(_dlHandle, "qemu_cleanup");
    if (!_qemuInit || !_qemuMainLoop || !_qemuCleanup) {
        dlclose(_dlHandle);
        _dlHandle = NULL;
        completion([NSError errorWithDomain:@"com.pocketwin.qemu" code:4 userInfo:@{NSLocalizedDescriptionKey: @"Failed to resolve QEMU symbols."}]);
        return;
    }

    _argv = [arguments copy];
    _env = [environment copy];
    _exitStatus = 0;
    _fatalExit = NO;
    _doneSem = dispatch_semaphore_create(0);

    __weak typeof(self) weakSelf = self;
    atexit_b(^{
        __strong typeof(self) strongSelf = weakSelf;
        if (strongSelf && pthread_self() == strongSelf->_qemuThread) {
            strongSelf->_fatalExit = YES;
            dispatch_semaphore_signal(strongSelf->_doneSem);
            pthread_exit(NULL);
        }
    });

    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_set_qos_class_np(&attr, QOS_CLASS_USER_INTERACTIVE, 0);
    pthread_attr_setstacksize(&attr, 8 * 1024 * 1024);

    self.isRunning = YES;
    pw_qemu_started_once = YES;
    int pErr = pthread_create(&_qemuThread, &attr, pw_qemu_thread_entry, (__bridge_retained void *)self);
    pthread_attr_destroy(&attr);

    if (pErr != 0) {
        self.isRunning = NO;
        dlclose(_dlHandle);
        _dlHandle = NULL;
        completion([NSError errorWithDomain:@"com.pocketwin.qemu" code:5 userInfo:@{NSLocalizedDescriptionKey: @"pthread_create failed."}]);
        return;
    }

    completion(nil);

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        dispatch_semaphore_wait(self->_doneSem, DISPATCH_TIME_FOREVER);
        if (self->_dlHandle) {
            dlclose(self->_dlHandle);
            self->_dlHandle = NULL;
        }
        NSInteger code = self->_fatalExit ? -1 : self->_exitStatus;
        NSString *msg = self->_fatalExit ? @"QEMU terminated abnormally via exit()." : nil;
        dispatch_async(dispatch_get_main_queue(), ^{
            self.isRunning = NO;
            onExit(code, msg);
        });
    });
}

- (void)stop {
    if (!self.isRunning) return;
    // Wait cleanly or trigger graceful guest shutdown via QMP/Guest
}

@end
