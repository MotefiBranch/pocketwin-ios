#pragma once

#include <string>
#include <vector>

namespace pocketwin {

struct LaunchManifest {
    std::wstring exePath;
    std::wstring workingDir;
    std::wstring args;
    std::wstring sharedDrive = L"Z:";
    std::wstring webdavUrl = L"http://10.0.2.2:8080/";
    bool autoShutdown = true;
    bool debugShell = false;
    int waitTimeoutSec = 30;
};

struct ParseResult {
    bool ok = false;
    LaunchManifest manifest;
    std::wstring error;
};

/// Parses a UTF-8 JSON `_launch.json` payload into a LaunchManifest.
ParseResult ParseLaunchManifestJson(const std::string& utf8Json);

/// Quotes an executable path and appends raw CLI args for CreateProcessW.
std::wstring BuildProcessCommandLine(const std::wstring& exePath, const std::wstring& args);

/// Infers parent directory from a Windows file path when workingDir is omitted.
std::wstring InferWorkingDirectory(const std::wstring& exePath);

}  // namespace pocketwin
