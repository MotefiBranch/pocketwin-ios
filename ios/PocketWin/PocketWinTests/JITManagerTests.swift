import XCTest
@testable import PocketWin

final class JITManagerTests: XCTestCase {
    func testBuildsValidStikDebugURL() {
        let url = JITManager.buildStikDebugURL(bundleIdentifier: "com.pocketwin.app")
        XCTAssertEqual(url?.absoluteString, "stikdebug://enable-jit?bundle-id=com.pocketwin.app")
    }

    func testRejectsEmptyBundleIdentifier() {
        XCTAssertNil(JITManager.buildStikDebugURL(bundleIdentifier: nil))
        XCTAssertNil(JITManager.buildStikDebugURL(bundleIdentifier: ""))
    }
}
