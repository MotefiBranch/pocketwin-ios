import XCTest
@testable import PocketWin

final class SharedFolderServerTests: XCTestCase {
    private var tempRoot: URL!
    private var sharedRoot: URL!
    private var gamesRoot: URL!

    override func setUp() {
        super.setUp()
        tempRoot = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        sharedRoot = tempRoot.appendingPathComponent("Shared", isDirectory: true)
        gamesRoot = tempRoot.appendingPathComponent("Games", isDirectory: true)
        try? FileManager.default.createDirectory(at: sharedRoot, withIntermediateDirectories: true)
        try? FileManager.default.createDirectory(at: gamesRoot, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: tempRoot)
        super.tearDown()
    }

    private func response(_ reply: WebDAVReply, file: StaticString = #filePath, line: UInt = #line) -> WebDAVHTTPResponse? {
        if case .response(let r) = reply {
            return r
        }
        XCTFail("expected an in-memory WebDAVHTTPResponse, got a streamed file", file: file, line: line)
        return nil
    }

    func testPutGetAndPropfindRoundTrip() throws {
        let handler = WebDAVHandler(sharedRoot: sharedRoot, gamesRoot: gamesRoot)
        let putResp = response(handler.handleRequest(
            method: "PUT",
            path: "/DavWWWRoot/save.dat",
            headers: [:],
            body: Data("SAVE_PAYLOAD".utf8)
        ))
        XCTAssertEqual(putResp?.statusCode, 201)

        // GET is streamed from disk rather than loaded into memory.
        guard case .file(let url, let size, let sendBody) =
            handler.handleRequest(method: "GET", path: "/save.dat", headers: [:], body: Data()) else {
            return XCTFail("expected GET to return a streamed file reply")
        }
        XCTAssertEqual(url.lastPathComponent, "save.dat")
        XCTAssertEqual(size, Int64("SAVE_PAYLOAD".utf8.count))
        XCTAssertTrue(sendBody)
        XCTAssertEqual(try String(contentsOf: url, encoding: .utf8), "SAVE_PAYLOAD")

        // HEAD advertises the length but streams no body.
        guard case .file(_, let headSize, let headBody) =
            handler.handleRequest(method: "HEAD", path: "/save.dat", headers: [:], body: Data()) else {
            return XCTFail("expected HEAD to return a streamed file reply")
        }
        XCTAssertEqual(headSize, Int64("SAVE_PAYLOAD".utf8.count))
        XCTAssertFalse(headBody)

        let propResp = response(handler.handleRequest(method: "PROPFIND", path: "/", headers: ["Depth": "1"], body: Data()))
        XCTAssertEqual(propResp?.statusCode, 207)
        let xml = String(data: propResp?.body ?? Data(), encoding: .utf8) ?? ""
        XCTAssertTrue(xml.contains("save.dat"))
        XCTAssertTrue(xml.contains("/Games/"))
    }

    func testBlocksPathTraversal() {
        let handler = WebDAVHandler(sharedRoot: sharedRoot, gamesRoot: gamesRoot)
        let resp = response(handler.handleRequest(method: "GET", path: "/../System/secret", headers: [:], body: Data()))
        XCTAssertEqual(resp?.statusCode, 403)
    }
}
