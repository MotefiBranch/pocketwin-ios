#include "../shell/LaunchManifest.h"

#include <cassert>
#include <iostream>
#include <string>

using namespace pocketwin;

static void TestParseValidManifest() {
    const std::string json = R"({
        "exePath": "Z:\\Games\\Hollow\\game.exe",
        "workingDir": "Z:\\Games\\Hollow",
        "args": "-screen-fullscreen 1 -force-d3d11",
        "sharedDrive": "Z:",
        "webdavUrl": "http://10.0.2.2:18080/",
        "autoShutdown": false,
        "debugShell": true,
        "waitTimeoutSec": 45
    })";

    ParseResult res = ParseLaunchManifestJson(json);
    assert(res.ok && "Expected valid manifest JSON to parse");
    assert(res.manifest.exePath == L"Z:\\Games\\Hollow\\game.exe");
    assert(res.manifest.workingDir == L"Z:\\Games\\Hollow");
    assert(res.manifest.args == L"-screen-fullscreen 1 -force-d3d11");
    assert(res.manifest.sharedDrive == L"Z:");
    assert(res.manifest.webdavUrl == L"http://10.0.2.2:18080/");
    assert(res.manifest.autoShutdown == false);
    assert(res.manifest.debugShell == true);
    assert(res.manifest.waitTimeoutSec == 45);
}

static void TestParseDefaultsAndInferredWorkingDir() {
    const std::string json = R"({"exePath": "C:\\Program Files\\My Game\\game.exe"})";
    ParseResult res = ParseLaunchManifestJson(json);
    assert(res.ok);
    assert(res.manifest.exePath == L"C:\\Program Files\\My Game\\game.exe");
    assert(res.manifest.workingDir == L"C:\\Program Files\\My Game");
    assert(res.manifest.autoShutdown == true);
    assert(res.manifest.debugShell == false);
    assert(res.manifest.waitTimeoutSec == 30);
}

static void TestParseRejectsMissingExePath() {
    const std::string json = R"({"args": "-run"})";
    ParseResult res = ParseLaunchManifestJson(json);
    assert(!res.ok);
    assert(!res.error.empty());
}

static void TestBuildProcessCommandLine() {
    std::wstring cmd = BuildProcessCommandLine(L"C:\\My Games\\Unity Title\\game.exe", L"-batchmode -logFile out.log");
    assert(cmd == L"\"C:\\My Games\\Unity Title\\game.exe\" -batchmode -logFile out.log");

    std::wstring cmdNoArgs = BuildProcessCommandLine(L"Z:\\game.exe", L"");
    assert(cmdNoArgs == L"\"Z:\\game.exe\"");
}

static void TestParseHandlesUtf8Bom() {
    const std::string bomJson = "\xEF\xBB\xBF{\"exePath\": \"Z:\\\\game.exe\"}";
    ParseResult res = ParseLaunchManifestJson(bomJson);
    assert(res.ok);
    assert(res.manifest.exePath == L"Z:\\game.exe");
}

int main() {
    TestParseValidManifest();
    TestParseDefaultsAndInferredWorkingDir();
    TestParseRejectsMissingExePath();
    TestBuildProcessCommandLine();
    TestParseHandlesUtf8Bom();
    std::cout << "All LaunchManifest unit tests passed (5/5).\n";
    return 0;
}
