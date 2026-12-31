import Combine
import SwiftUI
import UIKit

/// Thread-safe holder for the currently configured bridge client so the
/// background pairing thread can submit VoidLink's generated PIN without
/// hopping to the main actor first.
private final class PocketWinBridgeStore: @unchecked Sendable {
    static let shared = PocketWinBridgeStore()

    private let lock = NSLock()
    private var api: BridgeAPI?

    func update(_ api: BridgeAPI?) {
        lock.lock()
        self.api = api
        lock.unlock()
    }

    func current() -> BridgeAPI? {
        lock.lock()
        defer { lock.unlock() }
        return api
    }
}

private func pocketWinErrorText(_ error: Error) -> String {
    if let localized = error as? LocalizedError, let description = localized.errorDescription {
        return description
    }
    return error.localizedDescription
}

/// Bridges SwiftUI PocketWin state and VoidLink's Objective-C stream flow.
@MainActor
@objc(PocketWinVoidLink)
final class PocketWinVoidLink: NSObject {
    @objc static let shared = PocketWinVoidLink()

    private weak var mainFrame: MainFrameViewController?
    private var appModel: AppModel?
    private var hosting: UIViewController?
    private var apiObserver: AnyCancellable?
    private var overlayPresentRetries = 0
    // While VoidLink's stream view is being pushed (and while it is on
    // screen), the library overlay must stay dismissed. Dismissing the modal
    // triggers MainFrame's viewDidAppear:, which would otherwise re-present
    // the overlay on top of the loading stream controller.
    private var streamHandoffActive = false
    private var overlayPresentationGeneration = 0

    private override init() {
        super.init()
    }

    // MARK: - Attach

    @objc(pocketWinAttachToMainFrame:)
    func attach(to mainFrame: MainFrameViewController) {
        self.mainFrame = mainFrame
        guard appModel == nil else { return }

        let model = AppModel()
        model.onStreamReady = { [weak self] info in
            Task { @MainActor [weak self] in
                self?.streamReady(info)
            }
        }
        apiObserver = model.$api.sink { api in
            PocketWinBridgeStore.shared.update(api)
        }
        appModel = model

        let root = PocketWinRootView(app: model)
        let controller = UIHostingController(rootView: root)
        controller.view.backgroundColor = UIColor(Color.pwBackground)
        controller.modalPresentationStyle = .fullScreen
        hosting = controller
    }

    @objc(pocketWinMainFrameDidAppear)
    func mainFrameDidAppear() {
        overlayPresentRetries = 0
        presentOverlayIfNeeded()
    }

    private func presentOverlayIfNeeded() {
        guard !streamHandoffActive else { return }
        guard let hosting, let mainFrame else { return }
        guard hosting.presentingViewController == nil else { return }
        let presenter: UIViewController = mainFrame.navigationController ?? mainFrame
        // Wait until the main frame has actually finished its transition and
        // is in the window hierarchy; presenting during a pop or while another
        // controller (loading frame, alert) is on top is silently dropped by
        // UIKit.
        guard presenter.viewIfLoaded?.window != nil,
              presenter.presentedViewController == nil else {
            scheduleOverlayPresentationRetry()
            return
        }
        presenter.present(hosting, animated: false) { [weak self] in
            if hosting.presentingViewController == nil {
                self?.scheduleOverlayPresentationRetry()
            }
        }
    }

    private func scheduleOverlayPresentationRetry() {
        guard !streamHandoffActive else { return }
        guard overlayPresentRetries < 20 else { return }
        overlayPresentRetries += 1
        let generation = overlayPresentationGeneration
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self, self.overlayPresentationGeneration == generation else { return }
            self.presentOverlayIfNeeded()
        }
    }

    // MARK: - Stream handoff

    /// Called by MainFrame before it dismisses the library overlay to push
    /// VoidLink's stream view. Suppresses automatic overlay re-presentation
    /// until MainFrame reports that the stream view has been popped.
    @objc(pocketWinBeginStreamHandoff)
    func beginStreamHandoff() {
        streamHandoffActive = true
        overlayPresentationGeneration += 1
        overlayPresentRetries = 0
    }

    /// Called by MainFrame once it is back from the stream view and the
    /// library overlay should be shown again.
    @objc(pocketWinEndStreamHandoff)
    func endStreamHandoff() {
        streamHandoffActive = false
    }

    private func streamReady(_ info: StreamConnectInfo) {
        guard let mainFrame else { return }
        mainFrame.pocketwinLaunchHost(
            info.host,
            httpPort: info.httpPort,
            httpsPort: info.httpsPort,
            appUUID: info.appUUID,
            appName: info.appName
        )
    }

    /// Dismiss the library overlay right before pushing VoidLink's stream view.
    @objc(pocketWinDismissOverlayForLaunch:)
    func dismissOverlayForLaunch(_ completion: @escaping () -> Void) {
        // The modal dismissal makes MainFrame's viewDidAppear: run before the
        // stream segue is pushed; keep the overlay suppressed until the stream
        // returns.
        streamHandoffActive = true
        overlayPresentationGeneration += 1
        overlayPresentRetries = 0
        guard let hosting, hosting.presentingViewController != nil else {
            completion()
            return
        }
        hosting.dismiss(animated: false, completion: completion)
    }

    /// Called by MainFrame once it owns the launch transition, so the Play
    /// button can be used again when the user returns to the library.
    @objc(pocketWinStreamLaunchHandedOff)
    func streamLaunchHandedOff() {
        appModel?.completeStreamPreparation()
        PocketWinBridgeStore.shared.update(appModel?.api)
    }

    // MARK: - Apollo auto-pairing

    /// Submit VoidLink's generated PIN to Apollo through the bridge. Called
    /// from PairManager's background operation, so completion is also invoked off
    /// the main thread; MainFrame dispatches UI work to main.
    @objc(pocketWinApprovePairingPIN:completion:)
    nonisolated func approvePairingPIN(_ pin: String, completion: @escaping (Bool, String?) -> Void) {
        guard let api = PocketWinBridgeStore.shared.current() else {
            completion(false, "Connect PocketWin to your PC before launching a game.")
            return
        }
        Task {
            do {
                _ = try await api.approveApolloPairing(pin: pin, wait: false)
                completion(true, nil)
            } catch {
                completion(false, "The PC bridge could not approve the Apollo pairing PIN: \(pocketWinErrorText(error))")
            }
        }
    }

    /// Grant launch + input permissions to the newly paired Apollo client.
    /// Completion is invoked on the main actor.
    @objc(pocketWinConfirmPairingPermissionsWithCompletion:)
    func confirmPairingPermissions(_ completion: @escaping (Bool, String?) -> Void) {
        guard let api = appModel?.api ?? PocketWinBridgeStore.shared.current() else {
            completion(false, "Connect PocketWin to your PC before launching a game.")
            return
        }
        Task {
            do {
                let result = try await api.grantApolloClientPermissions()
                if result.clientPermissionsGranted == true {
                    completion(true, nil)
                } else {
                    completion(false, "Apollo paired the phone, but did not grant launch and input permissions to the new client. Check that the bridge is configured with Apollo admin credentials.")
                }
            } catch {
                completion(false, "Apollo paired the phone, but the bridge could not grant client permissions: \(pocketWinErrorText(error))")
            }
        }
    }

    // MARK: - Errors

    @objc(pocketWinShowError:)
    func showError(_ message: String) {
        guard let hosting, hosting.presentingViewController != nil else {
            appModel?.playAlert = PlayAlert(title: "Could not start game", message: message)
            return
        }
        let alert = UIAlertController(
            title: "Could not start game",
            message: message,
            preferredStyle: .alert
        )
        alert.addAction(UIAlertAction(title: "OK", style: .default))
        hosting.present(alert, animated: true)
    }
}
