import XCTest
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
}
