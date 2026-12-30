//
//  PairManager.h
//  Moonlight
//
//  Created by Diego Waxemberg on 10/19/14.
//  Copyright (c) 2014 Moonlight Stream. All rights reserved.
//

#import "HttpManager.h"

@protocol PairCallback <NSObject>

- (void) startPairing:(NSString*)PIN;
- (void) pairSuccessful:(NSData*)serverCert;
- (void) pairFailed:(NSString*)message;
- (void) alreadyPaired;

@optional
// PocketWin mode: lets the callback approve the PIN through the PC bridge
// while the blocking getservercert request is in flight. PairManager invokes
// autoApprovePairingWithPIN:completion: on a background queue; completion may
// be called from any thread. Returning success == NO aborts the pending
// pairing request so the UI fails with the supplied message.
- (BOOL) autoApprovePairing;
- (void) autoApprovePairingWithPIN:(NSString*)PIN completion:(void (^)(BOOL success, NSString * _Nullable errorMessage))completion;

@end

@interface PairManager : NSOperation
@property (copy) NSString *expectedHostUUID;
- (id) initWithManager:(HttpManager*)httpManager clientCert:(NSData*)clientCert callback:(id<PairCallback>)callback;
@end
