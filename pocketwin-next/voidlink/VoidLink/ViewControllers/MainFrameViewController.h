//
//  MainFrameViewController.h
//  Moonlight
//
//  Created by Diego Waxemberg on 1/17/14.
//  Copyright (c) 2014 Moonlight Stream. All rights reserved.
//
//  Modified by True砖家 since 2024.7.7
//  Copyright © 2024 True砖家 @ Bilibili. All rights reserved.
//

#import <UIKit/UIKit.h>
#import <CoreMedia/CoreMedia.h>
#import "DiscoveryManager.h"
#import "PairManager.h"
#import "StreamConfiguration.h"
#import "AppAssetManager.h"
#import "SWRevealViewController.h"

@class SettingsViewController;
@class TemporaryApp;
@class HostCollectionViewController;
@class DeeplinkCoordinator;

@interface MainFrameViewController : UICollectionViewController <DiscoveryCallback, PairCallback, AppAssetCallback, NSURLConnectionDelegate, SWRevealViewControllerDelegate, UITextFieldDelegate>


@property (nonatomic, strong) IBOutlet UIBarButtonItem *settingsButton;
@property (nonatomic, strong) IBOutlet UIBarButtonItem *profilesButton;
@property (weak, nonatomic) SettingsViewController *settingsViewController;
@property (nonatomic, strong) HostCollectionViewController *hostCollectionVC;
@property (nonatomic, strong, readonly) NSArray<TemporaryApp *> *sortedAppList;

@property (nonatomic, assign) bool settingsExpandedInStreamView;
@property (nonatomic, readonly) bool settingsViewExpanded;

#if !TARGET_OS_TV
@property (weak, nonatomic) IBOutlet UINavigationItem *navigationItem;
#endif

@property (nonatomic, strong, readonly) DeeplinkCoordinator *deeplinkCoordinator;
- (void)prepareDeeplinkHostView;
- (BOOL)wakeDeeplinkHost:(TemporaryHost *)host;
// Query a live authenticated snapshot; discovery may overwrite cached currentGame.
- (void)queryDeeplinkHost:(TemporaryHost *)host completion:(void (^)(BOOL success, BOOL busy, NSString *appID))completion NS_SWIFT_NAME(queryDeeplinkHost(_:completion:));
- (void)openDeeplinkHost:(TemporaryHost *)host showHiddenApps:(BOOL)showHiddenApps NS_SWIFT_NAME(openDeeplinkHost(_:showHiddenApps:));

- (void)expandSettingsView;
- (void)closeSettingViewAnimated:(BOOL)anaimated;
- (void)reloadStreamConfig:(TemporaryApp *)app;
- (bool)isIPhonePortrait;
- (bool)isInAppView;
- (bool)isStreaming;
- (TemporaryApp*)findRunningApp:(TemporaryHost*)host;
- (void)quitApp:(TemporaryApp* )app;
- (void)quitLaunchedApp;
// Completion is delivered on the main queue after exit is confirmed or fails.
- (void)quitApp:(TemporaryApp *)app completion:(void (^)(BOOL success))completion NS_SWIFT_NAME(quitApp(_:completion:));
- (void)quitApp:(TemporaryApp *)app showLoadingFrame:(BOOL)showLoadingFrame completion:(void (^)(BOOL success))completion NS_SWIFT_NAME(quitApp(_:showLoadingFrame:completion:));
- (void)launchApp:(TemporaryApp *)app;
- (void)quitRunningAppAndStart:(TemporaryApp *)app;
- (NSInteger)requestForBitrate:(NSInteger)bitrateKbps;

- (void)fillResolutionTable:(CMVideoDimensions *)resolutionTable externalDisplayMode:(NSInteger)externalDisplayMode;
- (void)setNeedsUpdateAllowedOrientation;

// PocketWin bridge-driven launch: connects to Apollo, auto-pairs if needed,
// fetches Apollo's app list, and opens VoidLink's stream for the game entry.
- (void)pocketwinLaunchHost:(NSString *)host
                   httpPort:(NSInteger)httpPort
                  httpsPort:(NSInteger)httpsPort
                    appUUID:(NSString *)appUUID
                    appName:(NSString *)appName;
// Called by StreamFrameViewController once the stream screen is actually on
// screen. Until then, a MainFrame viewDidAppear: during a PocketWin handoff is
// the dismissal of the library overlay, not a return from the stream.
- (void)pocketwinStreamFrameDidAppear;

@end
