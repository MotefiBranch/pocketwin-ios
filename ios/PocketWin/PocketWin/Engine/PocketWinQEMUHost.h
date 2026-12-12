#import <Foundation/Foundation.h>

NS_ASSUME_NONNULL_BEGIN

typedef void (^PocketWinQEMUExitHandler)(NSInteger exitCode, NSString * _Nullable errorMessage);

/// Loads `qemu-x86_64-softmmu.framework` in-process via `dlopen` and runs QEMU on a dedicated pthread,
/// matching UTM's iOS execution model with `atexit_b` thread isolation.
@interface PocketWinQEMUHost : NSObject

@property (nonatomic, readonly) BOOL isRunning;

- (void)startWithArguments:(NSArray<NSString *> *)arguments
               environment:(NSDictionary<NSString *, NSString *> *)environment
                 onExit:(PocketWinQEMUExitHandler)onExit
                completion:(void (^)(NSError * _Nullable error))completion;

- (void)stop;

@end

NS_ASSUME_NONNULL_END
