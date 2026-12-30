import XCTest
import UIKit
@testable import PocketWinNext

final class PocketWinNextTests: XCTestCase {
    func testBridgeEndpointNormalization() {
        XCTAssertEqual(
            BridgeEndpoint.normalize("192.168.0.11:9780"),
            "http://192.168.0.11:9780/api/v1"
        )
        XCTAssertEqual(
            BridgeEndpoint.normalize(" http://192.168.0.11:9780/ "),
            "http://192.168.0.11:9780/api/v1"
        )
        XCTAssertEqual(
            BridgeEndpoint.normalize("https://pc.tailnet.ts.net:9780/api/v1/"),
            "https://pc.tailnet.ts.net:9780/api/v1"
        )
        XCTAssertNil(BridgeEndpoint.normalize(""))
        XCTAssertNil(BridgeEndpoint.normalize("   "))
        XCTAssertNil(BridgeEndpoint.normalize("ftp://example.com"))
        XCTAssertNil(BridgeEndpoint.normalize("http://"))
        XCTAssertNil(BridgeEndpoint.normalize("http:///only-path"))
    }

    func testMetadataDecodingAndLabels() throws {
        let json = """
        {
          "gameId": "g_test",
          "status": "ready",
          "title": "Post Nut Calamity",
          "developer": "Neat Games",
          "version": "0.4.2",
          "updated": "2026-12-01",
          "description": "A long description.",
          "tags": ["Corruption", "Dating Sim"],
          "genres": ["3DCG", "corruption"],
          "images": [
            {
              "id": "0123456789abcdef01234567",
              "source": "lewdcorner",
              "width": 1600,
              "height": 900,
              "thumbPath": "/api/v1/images/0123456789abcdef01234567?size=thumb",
              "displayPath": "/api/v1/images/0123456789abcdef01234567?size=display"
            }
          ],
          "sources": {
            "f95": {
              "matched": true,
              "url": "https://f95zone.to/threads/12345/",
              "confidence": 1.0,
              "alternatives": [],
              "error": "",
              "needsAuth": false
            },
            "lewdcorner": {
              "matched": true,
              "url": "https://lewdcorner.com/threads/12345/",
              "confidence": 1.0,
              "error": ""
            }
          },
          "warnings": [],
          "fetchedAt": "2026-12-28T10:00:00Z",
          "lastAttemptAt": "2026-12-28T10:00:00Z",
          "stale": false,
          "refreshing": false,
          "cacheHit": true
        }
        """
        let metadata = try JSONDecoder().decode(GameMetadata.self, from: Data(json.utf8))
        XCTAssertEqual(metadata.displayTitle, "Post Nut Calamity")
        XCTAssertEqual(metadata.f95?.url, "https://f95zone.to/threads/12345/")
        XCTAssertEqual(metadata.lewdcorner?.needsAuth, false)
        XCTAssertTrue(metadata.hasF95Content)
        XCTAssertTrue(metadata.hasLewdCornerContent)
        XCTAssertTrue(metadata.hasUsefulContent)
        XCTAssertEqual(metadata.allLabels, ["3DCG", "corruption", "Dating Sim"])
        XCTAssertEqual(metadata.images.first?.source, "lewdcorner")
    }

    func testUnmatchedMetadataIsNotTreatedAsUsefulContent() throws {
        let json = """
        {
          "gameId": "g_unmatched",
          "status": "unmatched",
          "title": "",
          "description": "",
          "tags": [],
          "genres": [],
          "images": [],
          "sources": {
            "f95": {"matched": false, "needsAuth": true, "error": "Sign in on the PC.", "alternatives": []},
            "lewdcorner": {"matched": false, "error": "", "alternatives": []}
          },
          "warnings": ["F95: Sign in on the PC."]
        }
        """
        let metadata = try JSONDecoder().decode(GameMetadata.self, from: Data(json.utf8))
        XCTAssertFalse(metadata.hasUsefulContent)
        XCTAssertEqual(metadata.status, "unmatched")
        XCTAssertTrue(metadata.f95?.needsAuth == true)
        XCTAssertEqual(metadata.images.count, 0)
        XCTAssertEqual(metadata.displayTitle, "Untitled game")
    }

    func testPlaceholderUsesCatalogTitleAndShowsLoadingState() {
        let json = """
        {"id": "g_abc", "title": "Post Nut Calamity", "folderName": "Post Nut Calamity (v0.4.2)", "engine": "Unity", "lastPlayedAt": ""}
        """
        let game = try! JSONDecoder().decode(CatalogGame.self, from: Data(json.utf8))
        let metadata = GameMetadata.placeholder(for: game)
        XCTAssertEqual(metadata.status, "pending")
        XCTAssertTrue(metadata.refreshing)
        XCTAssertEqual(metadata.displayTitle, "Post Nut Calamity")
        XCTAssertTrue(metadata.images.isEmpty)
        XCTAssertTrue(metadata.warnings.isEmpty)
    }

    func testKeychainPairingTokenRoundTrip() {
        let token = "test-token-\(UUID().uuidString)"
        XCTAssertTrue(KeychainStore.save(token))
        XCTAssertEqual(KeychainStore.load(), token)
        KeychainStore.delete()
        XCTAssertNil(KeychainStore.load())
    }

    // MARK: - Custom touch controls

    func testVirtualKeyNamesAndChordParsing() {
        XCTAssertEqual(VirtualKeys.vk(named: "w"), VirtualKeys.w)
        XCTAssertEqual(VirtualKeys.vk(named: "Space"), VirtualKeys.space)
        XCTAssertEqual(VirtualKeys.vk(named: "ESC"), VirtualKeys.escape)
        XCTAssertEqual(VirtualKeys.vk(named: "Shift"), VirtualKeys.shift)
        XCTAssertEqual(VirtualKeys.vk(named: "F5"), 0x74)
        XCTAssertEqual(VirtualKeys.vk(named: "0x41"), 65)
        XCTAssertEqual(VirtualKeys.vk(named: "not-a-key"), nil)
        XCTAssertEqual(VirtualKeys.parseKeyList("Shift + W"), [VirtualKeys.shift, VirtualKeys.w])
        XCTAssertEqual(VirtualKeys.parseKeyList("ctrl,enter"), [0x11, VirtualKeys.enter])
        XCTAssertEqual(VirtualKeys.parseKeyList("W, W"), [VirtualKeys.w])
        XCTAssertNil(VirtualKeys.parseKeyList(""))
        XCTAssertNil(VirtualKeys.parseKeyList("W + Nope"))
        XCTAssertEqual(VirtualKeys.name(for: VirtualKeys.w), "W")
        XCTAssertEqual(VirtualKeys.displayList([VirtualKeys.shift, VirtualKeys.w]), "Shift,W")
    }

    func testWidgetGeometryAndClampingStayOnScreen() {
        let widget = TouchWidget(
            kind: .key, label: "", keys: [VirtualKeys.w],
            x: 0.95, y: -0.4, width: 2.0, height: 0.01, opacity: 4
        ).clamped()
        XCTAssertEqual(widget.width, 1.0)
        XCTAssertEqual(widget.height, 0.04)
        XCTAssertEqual(widget.x, 0.0)
        XCTAssertEqual(widget.y, 0.0)
        XCTAssertEqual(widget.opacity, 1.0)
        let moved = widget.moved(toX: 0.5, y: 0.5)
        XCTAssertEqual(moved.x, 0.0)
        XCTAssertEqual(moved.y, 0.5, accuracy: 0.0001)
        let clampedMove = TouchWidget(
            kind: .key, label: "W", keys: [VirtualKeys.w],
            x: 0.1, y: 0.1, width: 0.2, height: 0.2
        ).moved(toX: 0.95, y: 0.98)
        XCTAssertEqual(clampedMove.x, 0.8, accuracy: 0.0001)
        XCTAssertEqual(clampedMove.y, 0.8, accuracy: 0.0001)
        let resized = clampedMove.resized(toWidth: 0.01, height: 2.0)
        XCTAssertEqual(resized.width, 0.04, accuracy: 0.0001)
        XCTAssertEqual(resized.height, 1.0, accuracy: 0.0001)
        XCTAssertEqual(resized.x, 0.8, accuracy: 0.0001)
        XCTAssertEqual(resized.y, 0.0, accuracy: 0.0001)
        let key = TouchWidget(
            kind: .key, label: "Q", keys: [VirtualKeys.q, VirtualKeys.w],
            x: 0.1, y: 0.1, width: 0.1, height: 0.1
        )
        XCTAssertEqual(key.effectiveKeys, [VirtualKeys.q])
        let wheel = TouchWidget(
            kind: .wheel, label: "W", wheelDelta: 0,
            x: 0.1, y: 0.1, width: 0.1, height: 0.1
        )
        XCTAssertEqual(wheel.effectiveWheelDelta, 120)
        let dpad = TouchWidget(
            kind: .dpad, label: "D", keys: [VirtualKeys.w],
            x: 0.1, y: 0.1, width: 0.2, height: 0.2
        )
        XCTAssertEqual(dpad.effectiveKeys, [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d])

        let stick = TouchWidget.make(kind: .joystick, index: 0)
        XCTAssertEqual(stick.kind, .joystick)
        XCTAssertEqual(stick.effectiveKeys, [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d])
        var swapped = stick
        swapped.kind = .dpad
        swapped.keys = [VirtualKeys.q, VirtualKeys.d, VirtualKeys.e, VirtualKeys.f]
        XCTAssertEqual(swapped.effectiveKeys, [VirtualKeys.q, VirtualKeys.d, VirtualKeys.e, VirtualKeys.f])
        XCTAssertEqual(
            TouchWidget(
                kind: .joystick, label: "S", keys: [VirtualKeys.w],
                x: 0.1, y: 0.1, width: 0.2, height: 0.2
            ).effectiveKeys,
            [VirtualKeys.w, VirtualKeys.a, VirtualKeys.s, VirtualKeys.d]
        )
    }

    func testDirectionalControlMapsFingerPositionAnywhereInBounds() {
        let bounds = CGRect(x: 0, y: 0, width: 100, height: 100)
        let deadzone = 0.22
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 50, y: 10), bounds: bounds, deadzone: deadzone), [0])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 10, y: 50), bounds: bounds, deadzone: deadzone), [1])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 50, y: 90), bounds: bounds, deadzone: deadzone), [2])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 90, y: 50), bounds: bounds, deadzone: deadzone), [3])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 50, y: 50), bounds: bounds, deadzone: deadzone), [])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 88, y: 12), bounds: bounds, deadzone: deadzone), [0, 3])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 12, y: 88), bounds: bounds, deadzone: deadzone), [1, 2])
        // Sliding from W toward A releases W and presses A, even when the
        // finger never lifted from the original touch point.
        let w = DirectionalControlUIView.directions(for: CGPoint(x: 50, y: 8), bounds: bounds, deadzone: deadzone)
        let a = DirectionalControlUIView.directions(for: CGPoint(x: 8, y: 50), bounds: bounds, deadzone: deadzone)
        XCTAssertEqual(w, [0])
        XCTAssertEqual(a, [1])
        XCTAssertTrue(w.isDisjoint(with: a))
        // Dragging outside the widget continues to resolve to the nearest edge.
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 50, y: -40), bounds: bounds, deadzone: deadzone), [0])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 140, y: 50), bounds: bounds, deadzone: deadzone), [3])
    }

    func testDirectionalControlTracksFingerPositionAcrossWholeWidget() {
        let bounds = CGRect(x: 0, y: 0, width: 120, height: 120)
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 60, y: 60), bounds: bounds, deadzone: 0.12), [])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 62, y: 58), bounds: bounds, deadzone: 0.12), [])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 60, y: 8), bounds: bounds, deadzone: 0.12), [0])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 8, y: 60), bounds: bounds, deadzone: 0.12), [1])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 60, y: 112), bounds: bounds, deadzone: 0.12), [2])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 112, y: 60), bounds: bounds, deadzone: 0.12), [3])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 108, y: 12), bounds: bounds, deadzone: 0.12), [0, 3])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 12, y: 12), bounds: bounds, deadzone: 0.12), [0, 1])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 108, y: 108), bounds: bounds, deadzone: 0.12), [2, 3])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 12, y: 108), bounds: bounds, deadzone: 0.12), [1, 2])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 60, y: 70), bounds: bounds, deadzone: 0.22), [])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 112, y: 60), bounds: bounds, deadzone: 0.22), [3])
        XCTAssertEqual(DirectionalControlUIView.directions(for: CGPoint(x: 500, y: -50), bounds: bounds, deadzone: 0.12), [0, 3])
    }

    func testPostNutCalamityPresetCoversControlKinds() {
        let json = """
        {"id": "g_pnc", "title": "Post Nut Calamity", "folderName": "Post Nut Calamity", "engine": "Unity", "lastPlayedAt": ""}
        """
        let game = try! JSONDecoder().decode(CatalogGame.self, from: Data(json.utf8))
        let profile = TouchProfile.preset(for: game)
        XCTAssertEqual(profile.name, "Post Nut Calamity")
        let kinds = Set(profile.widgets.map { $0.kind })
        XCTAssertTrue(kinds.contains(.dpad))
        XCTAssertTrue(kinds.contains(.trackpad))
        XCTAssertTrue(kinds.contains(.mouseButton))
        XCTAssertTrue(kinds.contains(.wheel))
        XCTAssertTrue(kinds.contains(.key))
        XCTAssertTrue(kinds.contains(.chord))
        XCTAssertTrue(profile.widgets.allSatisfy { widget in
            widget.x >= 0 && widget.y >= 0 && widget.x + widget.width <= 1.0001 && widget.y + widget.height <= 1.0001
        })
        XCTAssertEqual(Set(profile.widgets.map { $0.id }).count, profile.widgets.count)
    }

    func testTouchProfileStoreRoundTripAndExportImport() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("pocketwin-profile-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let store = TouchProfileStore(directory: directory)
        var custom = TouchProfile.standardPreset()
        custom.name = "My layout"
        custom.widgets[0].x = 0.2
        custom.widgets[0].opacity = 0.5
        try store.save(custom, for: "g/odd id")
        let loaded = try XCTUnwrap(store.load(gameID: "g/odd id"))
        XCTAssertEqual(loaded.name, "My layout")
        XCTAssertEqual(loaded.widgets.count, custom.widgets.count)
        XCTAssertEqual(loaded.widgets[0].x, 0.2, accuracy: 0.0001)
        XCTAssertEqual(loaded.widgets[0].opacity, 0.5, accuracy: 0.0001)

        let exported = try loaded.exportData()
        let imported = try TouchProfile.decode(exported)
        XCTAssertEqual(imported, loaded)
        XCTAssertEqual(TouchProfileStore.fileName(for: "g/odd id"), "g_odd_id.json")
        XCTAssertNil(store.load(gameID: "missing"))

        let legacy = Data("""
        {"name": "Old export", "widgets": [{"kind": "key", "keys": [87]}]}
        """.utf8)
        let decoded = try TouchProfile.decode(legacy)
        XCTAssertEqual(decoded.name, "Old export")
        XCTAssertEqual(decoded.widgets.count, 1)
        XCTAssertEqual(decoded.widgets[0].label, "Key")
        XCTAssertEqual(decoded.widgets[0].x, 0.4, accuracy: 0.0001)
        XCTAssertEqual(decoded.surfaceMode, .trackpad)
        XCTAssertThrowsError(try TouchProfile.decode(Data("not json".utf8)))
    }

    func testTouchProfileSurfaceModeRoundTripAndEditor() throws {
        // Touchpad is the default and first picker option, matching VoidLink's
        // default touch mode; raw values stay stable for saved profiles.
        XCTAssertEqual(TouchSurfaceMode.allCases.map(\.rawValue), ["trackpad", "hybrid", "direct"])
        var profile = TouchProfile.standardPreset()
        XCTAssertEqual(profile.surfaceMode, .trackpad)
        XCTAssertEqual(profile.surfaceMode.title, "Touchpad")
        profile.surfaceMode = .hybrid
        profile.name = "Hybrid layout"

        let data = try profile.exportData()
        let decoded = try TouchProfile.decode(data)
        XCTAssertEqual(decoded.surfaceMode, .hybrid)
        XCTAssertEqual(decoded, profile)

        // Unknown modes fall back to the default touchpad mode.
        let exotic = Data("""
        {"name": "Future export", "surfaceMode": "gyro-magic", "widgets": []}
        """.utf8)
        let fallback = try TouchProfile.decode(exotic)
        XCTAssertEqual(fallback.surfaceMode, .trackpad)

        // Profiles saved before v2 (including ones that explicitly saved the
        // old hybrid default) migrate to Touchpad once; v2 keeps the choice.
        XCTAssertEqual(decoded.version, TouchProfile.currentVersion)
        let oldHybrid = Data("""
        {"version": 1, "name": "Old hybrid", "surfaceMode": "hybrid", "widgets": []}
        """.utf8)
        let migrated = try TouchProfile.decode(oldHybrid)
        XCTAssertEqual(migrated.surfaceMode, .trackpad)
        XCTAssertEqual(migrated.version, TouchProfile.currentVersion)
        let keptHybrid = Data("""
        {"version": 2, "name": "Chosen hybrid", "surfaceMode": "hybrid", "widgets": []}
        """.utf8)
        XCTAssertEqual(try TouchProfile.decode(keptHybrid).surfaceMode, .hybrid)

        let editor = TouchProfileEditor(profile: profile)
        editor.setSurfaceMode(.direct)
        XCTAssertEqual(editor.profile.surfaceMode, .direct)
        XCTAssertTrue(editor.canUndo)
        // Setting the same mode again is a no-op and does not grow undo.
        let undoProfile = editor.profile
        editor.setSurfaceMode(.direct)
        XCTAssertEqual(editor.profile, undoProfile)
        editor.undo()
        XCTAssertEqual(editor.profile.surfaceMode, .hybrid)
    }

    func testTouchModeThresholdsAndSensitivity() {
        XCTAssertEqual(TouchStyle.dragThreshold(for: .hybrid), 10)
        XCTAssertEqual(TouchStyle.dragThreshold(for: .trackpad), 6)
        XCTAssertEqual(TouchStyle.dragThreshold(for: .direct), 10)
        XCTAssertLessThan(TouchStyle.dragThreshold(for: .trackpad), TouchStyle.dragThreshold(for: .hybrid))
        XCTAssertGreaterThan(TouchStyle.dragSensitivity(for: .trackpad), TouchStyle.dragSensitivity(for: .hybrid))
        XCTAssertGreaterThan(TouchStyle.dragSensitivity(for: .hybrid), TouchStyle.dragSensitivity(for: .direct))
        XCTAssertEqual(TouchStyle.dragSensitivity(for: .direct), 1.0)
        // Touchpad pointer gain matches VoidLink's Relative Touch mode on
        // iPhone (4.3605), so drags move the cursor at the same speed.
        XCTAssertEqual(TouchStyle.dragSensitivity(for: .trackpad), 4.3605, accuracy: 0.0001)
        // A normal tap or the start of a drag must finish/leave pending state
        // before the stationary long-press warps the pointer to the finger.
        XCTAssertGreaterThanOrEqual(TouchSurfaceUIView.longPressDelay, 0.3)
        // Double-tap-drag window matches VoidLink's quick tap interval and
        // generous 300 pt adjacency so the two taps can be anywhere nearby.
        XCTAssertEqual(TouchSurfaceUIView.doubleTapInterval, 0.2, accuracy: 0.0001)
        XCTAssertEqual(TouchSurfaceUIView.doubleTapDistance, 300, accuracy: 0.0001)
    }

    func testTouchpadAcceptsLetterboxBarsWhileTouchscreenModesDoNot() {
        let container = CGSize(width: 852, height: 393)
        let aspect = 16.0 / 9.0
        let rect = VideoFit.rect(in: container, aspect: aspect)
        let inside = CGPoint(x: rect.minX + rect.width * 0.5, y: rect.midY)
        let leftBar = CGPoint(x: 6, y: rect.midY)
        let rightBar = CGPoint(x: container.width - 6, y: rect.midY)

        for mode in TouchSurfaceMode.allCases {
            XCTAssertTrue(TouchStyle.acceptsSurfaceTouch(at: inside, in: container, aspect: aspect, mode: mode))
        }
        // Touchpad is relative, so the pointer can be moved/tapped from the
        // black bars anywhere on screen. Touchscreen modes map game pixels
        // and must keep ignoring the bars.
        XCTAssertTrue(TouchStyle.acceptsSurfaceTouch(at: leftBar, in: container, aspect: aspect, mode: .trackpad))
        XCTAssertTrue(TouchStyle.acceptsSurfaceTouch(at: rightBar, in: container, aspect: aspect, mode: .trackpad))
        XCTAssertFalse(TouchStyle.acceptsSurfaceTouch(at: leftBar, in: container, aspect: aspect, mode: .hybrid))
        XCTAssertFalse(TouchStyle.acceptsSurfaceTouch(at: rightBar, in: container, aspect: aspect, mode: .hybrid))
        XCTAssertFalse(TouchStyle.acceptsSurfaceTouch(at: leftBar, in: container, aspect: aspect, mode: .direct))
        XCTAssertFalse(TouchStyle.acceptsSurfaceTouch(at: rightBar, in: container, aspect: aspect, mode: .direct))
    }

    func testCustomPresetStoreSavesLoadsUpdatesAndDeletes() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("pocketwin-presets-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let store = TouchPresetStore(directory: directory)

        var layout = TouchProfile.standardPreset()
        layout.widgets[0].x = 0.1
        let saved = try store.save(layout, named: "  My Dash Layout  ")
        XCTAssertEqual(saved.name, "My Dash Layout")
        XCTAssertEqual(store.loadAll().map(\.name), ["My Dash Layout"])
        XCTAssertEqual(store.loadAll()[0].widgets[0].x, 0.1, accuracy: 0.0001)
        XCTAssertThrowsError(try store.save(layout, named: "   "))

        // Saving under the same name updates the existing preset file.
        var changed = saved
        changed.widgets[0].x = 0.2
        let updated = try store.save(changed, named: "my dash layout")
        XCTAssertEqual(updated.id, saved.id)
        XCTAssertEqual(store.loadAll().count, 1)
        XCTAssertEqual(store.loadAll()[0].widgets[0].x, 0.2, accuracy: 0.0001)

        try store.delete(updated)
        XCTAssertTrue(store.loadAll().isEmpty)
    }

    func testTouchProfileEditorPresetsUndoAndMutations() {
        let editor = TouchProfileEditor(profile: TouchProfile.standardPreset())
        let initialCount = editor.profile.widgets.count
        let id = editor.addWidget(.wheel)
        XCTAssertEqual(editor.profile.widgets.count, initialCount + 1)
        XCTAssertTrue(editor.canUndo)
        XCTAssertNotNil(editor.widget(id: id))

        editor.liveUpdateWidget(id: id) { widget in
            widget.x = 0.33
            widget.wheelDelta = -120
        }
        XCTAssertEqual(editor.widget(id: id)?.x ?? 0, 0.33, accuracy: 0.0001)

        editor.updateWidget(id: id) { widget in
            widget.opacity = 0.95
        }
        XCTAssertEqual(editor.widget(id: id)?.opacity ?? 0, 0.95, accuracy: 0.0001)

        editor.removeWidget(id: id)
        XCTAssertNil(editor.widget(id: id))
        XCTAssertEqual(editor.profile.widgets.count, initialCount)

        editor.applyPreset(TouchProfile.postNutCalamityPreset())
        XCTAssertEqual(editor.profile.name, "Post Nut Calamity")
        XCTAssertFalse(editor.profile.id.uuidString.isEmpty)

        editor.clearWidgets()
        XCTAssertTrue(editor.profile.widgets.isEmpty)
        while editor.canUndo {
            editor.undo()
        }
        XCTAssertEqual(editor.profile.name, "Standard")
        XCTAssertFalse(editor.canUndo)
    }

    func testDrainOneHandlesCoalescedAndPartialPackets() {
        let status = PWG2.encode(type: .status, payload: Data("{\"state\":\"streaming\"}".utf8))
        let input = PWG2.encode(type: .inputKey, payload: Data("{\"vk\":87}".utf8))
        let audio = PWG2.encode(type: .audio, payload: Data([0, 0, 0xAC, 0x44, 0, 1, 1, 2]))
        let splitIndex = audio.count - 3

        var buffer = Data()
        buffer.append(status)
        buffer.append(input)
        buffer.append(audio.prefix(splitIndex))
        XCTAssertEqual(buffer.startIndex, 0)

        let firstResult = PWG2.drainOne(from: &buffer)
        XCTAssertEqual(firstResult, .message(type: PWG2MessageType.status.rawValue, payload: Data("{\"state\":\"streaming\"}".utf8)))
        XCTAssertEqual(buffer.startIndex, 0)
        let secondResult = PWG2.drainOne(from: &buffer)
        XCTAssertEqual(secondResult, .message(type: PWG2MessageType.inputKey.rawValue, payload: Data("{\"vk\":87}".utf8)))
        let partialResult = PWG2.drainOne(from: &buffer)
        XCTAssertEqual(partialResult, .needMore)
        XCTAssertEqual(buffer.count, splitIndex)
        XCTAssertEqual(buffer.startIndex, 0)

        buffer.append(audio.suffix(3))
        let chunkPayload = Data([0, 0, 0xAC, 0x44, 0, 1, 1, 2])
        let audioResult = PWG2.drainOne(from: &buffer)
        XCTAssertEqual(audioResult, .message(type: PWG2MessageType.audio.rawValue, payload: chunkPayload))
        XCTAssertTrue(buffer.isEmpty)
        let emptyResult = PWG2.drainOne(from: &buffer)
        XCTAssertEqual(emptyResult, .needMore)

        buffer.append(contentsOf: [0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08])
        let invalidResult = PWG2.drainOne(from: &buffer)
        XCTAssertEqual(invalidResult, .invalid)
    }

    func testDrainOneSurvivesRepeatedRemovalAndKeepsOrder() {
        let first = PWG2.encode(type: .ping, payload: Data("a".utf8))
        let second = PWG2.encode(type: .pong, payload: Data("bb".utf8))
        let last = PWG2.encode(type: .inputMouse, payload: Data("{}".utf8))
        var buffer = Data()
        buffer.append(first)
        buffer.append(second)
        buffer.append(last)
        var types: [UInt8] = []
        var payloads: [Data] = []
        drainLoop: while buffer.count >= PWG2.headerSize {
            let result = PWG2.drainOne(from: &buffer)
            switch result {
            case .needMore:
                break drainLoop
            case .invalid:
                XCTFail("Unexpected invalid stream packet")
                return
            case .message(let type, let payload):
                types.append(type)
                payloads.append(payload)
            }
        }
        XCTAssertEqual(types, [PWG2MessageType.ping.rawValue, PWG2MessageType.pong.rawValue, PWG2MessageType.inputMouse.rawValue])
        XCTAssertEqual(payloads, [Data("a".utf8), Data("bb".utf8), Data("{}".utf8)])
        XCTAssertEqual(buffer.startIndex, 0)
    }

    func testFrameAndAudioDecodingAcceptOffsetSlices() throws {
        let framePayload = Data([0, 0, 0, 1, 0, 0, 0, 0, 0, 2, 0, 2, 0xFF, 0xD8, 0xFF, 0xD9, 0x00, 0x01])
        let wrappedFrame = Data([1, 2, 3]) + framePayload
        let frameSlice = wrappedFrame[3...]
        XCTAssertNotEqual(frameSlice.startIndex, 0)
        let frame = try XCTUnwrap(PWG2Frame(payload: frameSlice))
        XCTAssertEqual(frame.width, 2)
        XCTAssertEqual(frame.height, 2)
        XCTAssertEqual(frame.jpeg, Data([0xFF, 0xD8, 0xFF, 0xD9, 0x00, 0x01]))

        let audioPayload = Data([0, 0, 0xAC, 0x44, 0, 2, 1, 2, 3, 4])
        let wrappedAudio = Data([9, 9]) + audioPayload
        let audioSlice = wrappedAudio[2...]
        XCTAssertNotEqual(audioSlice.startIndex, 0)
        let chunk = try XCTUnwrap(PWG2AudioChunk(payload: audioSlice))
        XCTAssertEqual(chunk.sampleRate, 44100)
        XCTAssertEqual(chunk.channels, 2)
        XCTAssertEqual(chunk.pcm, Data([1, 2, 3, 4]))
    }

    func testKeyHoldTrackerKeepsOverlappingKeysHeldUntilLastRelease() {
        var tracker = KeyHoldTracker()
        // D-pad holds W; pressing Shift+W (dash) then releasing it must not
        // release W while the D-pad still owns it.
        XCTAssertTrue(tracker.press(VirtualKeys.w))
        XCTAssertTrue(tracker.press(VirtualKeys.shift))
        XCTAssertFalse(tracker.press(VirtualKeys.w))
        XCTAssertTrue(tracker.release(VirtualKeys.shift))
        XCTAssertFalse(tracker.release(VirtualKeys.w))
        XCTAssertTrue(tracker.release(VirtualKeys.w))
        XCTAssertTrue(tracker.release(VirtualKeys.w))

        // A fresh press after all holders released is forwarded again.
        XCTAssertTrue(tracker.press(VirtualKeys.w))
        tracker.reset()
        XCTAssertTrue(tracker.press(VirtualKeys.w))
    }

    func testInputLockProtocolAndDefaultState() {
        XCTAssertEqual(PWG2MessageType.inputLock.rawValue, 0x33)
        let session = StreamSession()
        XCTAssertTrue(session.inputLocked)
        session.setInputLocked(false)
        XCTAssertFalse(session.inputLocked)
        session.setInputLocked(true)
        XCTAssertTrue(session.inputLocked)
    }

    // MARK: - Video fit / touch mapping / hidden UI

    func testVideoFitMatchesAspectFitImageInLandscapeAndPortrait() {
        let landscape = CGSize(width: 852, height: 393)
        let landscapeRect = VideoFit.rect(in: landscape, aspect: 16.0 / 9.0)
        XCTAssertEqual(landscapeRect.height, 393, accuracy: 0.001)
        XCTAssertEqual(landscapeRect.width, 393 * 16.0 / 9.0, accuracy: 0.001)
        XCTAssertEqual(landscapeRect.minY, 0, accuracy: 0.001)
        XCTAssertEqual(landscapeRect.midX, landscape.width / 2, accuracy: 0.001)
        XCTAssertGreaterThan(landscapeRect.minX, 60)

        let portrait = CGSize(width: 393, height: 852)
        let portraitRect = VideoFit.rect(in: portrait, aspect: 16.0 / 9.0)
        XCTAssertEqual(portraitRect.width, 393, accuracy: 0.001)
        XCTAssertEqual(portraitRect.height, 393 * 9.0 / 16.0, accuracy: 0.001)
        XCTAssertEqual(portraitRect.minX, 0, accuracy: 0.001)
        XCTAssertEqual(portraitRect.midY, portrait.height / 2, accuracy: 0.001)

        // A matching 16:9 container fills it exactly; invalid aspects fall back
        // to the full container instead of dividing by zero.
        let matching = VideoFit.rect(in: CGSize(width: 640, height: 360), aspect: 16.0 / 9.0)
        XCTAssertEqual(matching.width, 640, accuracy: 0.001)
        XCTAssertEqual(matching.height, 360, accuracy: 0.001)
        let invalid = VideoFit.rect(in: CGSize(width: 500, height: 400), aspect: 0)
        XCTAssertEqual(invalid.width, 500, accuracy: 0.001)
        XCTAssertEqual(invalid.height, 400, accuracy: 0.001)
    }

    func testTouchMappingUsesFittedGameRectNotFullScreen() {
        let container = CGSize(width: 852, height: 393)
        let aspect = 16.0 / 9.0
        let rect = VideoFit.rect(in: container, aspect: aspect)

        // 10% inside the video from the left edge, 25% from the top must stay
        // 0.10 / 0.25 even though the game is pillar-boxed on the screen.
        let touch = CGPoint(x: rect.minX + rect.width * 0.10, y: rect.minY + rect.height * 0.25)
        let mapped = VideoFit.normalized(touch, in: container, aspect: aspect)
        XCTAssertNotNil(mapped)
        XCTAssertEqual(mapped?.x ?? -1, 0.10, accuracy: 0.0001)
        XCTAssertEqual(mapped?.y ?? -1, 0.25, accuracy: 0.0001)

        // Edges of the video map to 0 and 1.
        let topLeft = VideoFit.normalized(CGPoint(x: rect.minX, y: rect.minY), in: container, aspect: aspect)
        XCTAssertEqual(topLeft?.x ?? -1, 0, accuracy: 0.0001)
        XCTAssertEqual(topLeft?.y ?? -1, 0, accuracy: 0.0001)
        let bottomRight = VideoFit.normalized(CGPoint(x: rect.maxX, y: rect.maxY), in: container, aspect: aspect)
        XCTAssertEqual(bottomRight?.x ?? -1, 1, accuracy: 0.0001)
        XCTAssertEqual(bottomRight?.y ?? -1, 1, accuracy: 0.0001)

        // Black bars are not game pixels, so taps there do nothing.
        XCTAssertNil(VideoFit.normalized(CGPoint(x: 8, y: rect.midY), in: container, aspect: aspect))
        XCTAssertNil(VideoFit.normalized(CGPoint(x: container.width - 8, y: rect.midY), in: container, aspect: aspect))

        // Dragging a held touch beyond the video clamps to the nearest edge.
        let clamped = VideoFit.clampedNormalized(CGPoint(x: -50, y: container.height + 50), in: container, aspect: aspect)
        XCTAssertEqual(clamped.x, 0, accuracy: 0.0001)
        XCTAssertEqual(clamped.y, 1, accuracy: 0.0001)
        let clampedOther = VideoFit.clampedNormalized(CGPoint(x: container.width + 50, y: -50), in: container, aspect: aspect)
        XCTAssertEqual(clampedOther.x, 1, accuracy: 0.0001)
        XCTAssertEqual(clampedOther.y, 0, accuracy: 0.0001)
    }

    func testAbsoluteTouchTapVsDragThreshold() {
        let start = CGPoint(x: 200, y: 200)
        // Small finger wobble during a tap stays a click.
        XCTAssertFalse(TouchSurfaceUIView.isDrag(from: start, to: CGPoint(x: 205, y: 204)))
        // Moving past the threshold turns the same touch into a drag.
        XCTAssertTrue(TouchSurfaceUIView.isDrag(from: start, to: CGPoint(x: 210, y: 200)))
        XCTAssertTrue(TouchSurfaceUIView.isDrag(from: start, to: CGPoint(x: 200, y: 215)))
        // Diagonal movement uses Euclidean distance, not per-axis.
        XCTAssertFalse(TouchSurfaceUIView.isDrag(from: start, to: CGPoint(x: 207, y: 207)))
        XCTAssertTrue(TouchSurfaceUIView.isDrag(from: start, to: CGPoint(x: 208, y: 208)))
    }

    func testHiddenUIRestoreButtonStaysOffTheGame() {
        let button = CGSize(width: 36, height: 32)
        let landscape = CGSize(width: 852, height: 393)
        let landscapeVideo = VideoFit.rect(in: landscape, aspect: 16.0 / 9.0)
        let landscapeCenter = VideoFit.restoreButtonCenter(in: landscape, aspect: 16.0 / 9.0, buttonSize: button)
        // Sits in the right pillar bar, vertically centred.
        XCTAssertGreaterThan(landscapeCenter.x - button.width / 2, landscapeVideo.maxX)
        XCTAssertLessThan(landscapeCenter.x + button.width / 2, landscape.width)
        XCTAssertEqual(landscapeCenter.y, landscape.height / 2, accuracy: 0.001)

        let portrait = CGSize(width: 393, height: 852)
        let portraitVideo = VideoFit.rect(in: portrait, aspect: 16.0 / 9.0)
        let portraitCenter = VideoFit.restoreButtonCenter(in: portrait, aspect: 16.0 / 9.0, buttonSize: button)
        // Sits in the bottom letterbox bar, horizontally centred.
        XCTAssertGreaterThan(portraitCenter.y - button.height / 2, portraitVideo.maxY)
        XCTAssertEqual(portraitCenter.x, portrait.width / 2, accuracy: 0.001)

        // With no bars at all it falls back to the top-right corner.
        let full = CGSize(width: 640, height: 360)
        let fullCenter = VideoFit.restoreButtonCenter(in: full, aspect: 16.0 / 9.0, buttonSize: button)
        XCTAssertEqual(fullCenter.x, full.width - button.width / 2 - 10, accuracy: 0.001)
        XCTAssertEqual(fullCenter.y, button.height / 2 + 10, accuracy: 0.001)
    }
}
