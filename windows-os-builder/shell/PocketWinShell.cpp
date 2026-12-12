#include "LaunchManifest.h"

#include <windows.h>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>

namespace {

std::string ReadAllBytes(const std::wstring& path) {
    HANDLE hFile = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (hFile == INVALID_HANDLE_VALUE) return "";
    LARGE_INTEGER size{};
    if (!GetFileSizeEx(hFile, &size) || size.QuadPart <= 0 || size.QuadPart > 1048576) {
        CloseHandle(hFile);
        return "";
    }
    std::string buffer(static_cast<size_t>(size.QuadPart), '\0');
    DWORD read = 0;
    BOOL ok = ReadFile(hFile, buffer.data(), static_cast<DWORD>(buffer.size()), &read, nullptr);
    CloseHandle(hFile);
    if (!ok) return "";
    buffer.resize(read);
    return buffer;
}

bool FileExists(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY);
}

bool RunHiddenCommand(const std::wstring& commandLine, DWORD timeoutMs = 15000) {
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE;
    PROCESS_INFORMATION pi{};
    std::wstring mutableCmd = commandLine;
    if (!CreateProcessW(nullptr, mutableCmd.data(), nullptr, nullptr, FALSE,
                        CREATE_NO_WINDOW, nullptr, nullptr, &si, &pi)) {
        return false;
    }
    WaitForSingleObject(pi.hProcess, timeoutMs);
    DWORD code = 1;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    return code == 0;
}

void EnsureSharedDriveMounted(const std::wstring& driveLetter, const std::wstring& webdavUrl) {
    if (FileExists(driveLetter + L"\\_launch.json")) {
        return;
    }
    // Attempt WebClient WebDAV mount against QEMU SLIRP host loopback (10.0.2.2)
    RunHiddenCommand(L"net.exe start WebClient", 5000);
    std::wstring netUse = L"net.exe use " + driveLetter + L" \"" + webdavUrl + L"\" /persistent:no";
    RunHiddenCommand(netUse, 10000);
}

std::wstring WaitForManifest(const std::wstring& explicitManifest, int timeoutSec) {
    if (!explicitManifest.empty()) {
        return explicitManifest;
    }
    const std::wstring candidates[] = {
        L"Z:\\_launch.json",
        L"D:\\_launch.json",
        L"C:\\PocketWin\\_launch.json"
    };
    const DWORD deadline = GetTickCount() + static_cast<DWORD>(timeoutSec) * 1000;
    while (GetTickCount() < deadline) {
        EnsureSharedDriveMounted(L"Z:", L"http://10.0.2.2:8080/");
        for (const auto& c : candidates) {
            if (FileExists(c)) {
                return c;
            }
        }
        Sleep(500);
    }
    return L"";
}

void TriggerPowerOff() {
    HANDLE hToken = nullptr;
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, &hToken)) {
        TOKEN_PRIVILEGES tkp{};
        if (LookupPrivilegeValueW(nullptr, L"SeShutdownPrivilege", &tkp.Privileges[0].Luid)) {
            tkp.PrivilegeCount = 1;
            tkp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED;
            AdjustTokenPrivileges(hToken, FALSE, &tkp, 0, nullptr, nullptr);
        }
        CloseHandle(hToken);
    }
    if (!ExitWindowsEx(EWX_POWEROFF | EWX_FORCEIFHUNG, SHTDN_REASON_MAJOR_APPLICATION)) {
        RunHiddenCommand(L"shutdown.exe /s /t 0 /f", 5000);
    }
}

void LaunchRecoveryCmd() {
    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    std::wstring cmd = L"cmd.exe";
    if (CreateProcessW(nullptr, cmd.data(), nullptr, nullptr, FALSE, 0, nullptr, L"C:\\PocketWin", &si, &pi)) {
        WaitForSingleObject(pi.hProcess, INFINITE);
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    }
}

}  // namespace

int wmain(int argc, wchar_t* argv[]) {
    bool dryRun = false;
    std::wstring explicitManifest;

    for (int i = 1; i < argc; ++i) {
        std::wstring arg = argv[i];
        if (arg == L"--dry-run") {
            dryRun = true;
        } else if (arg == L"--manifest" && i + 1 < argc) {
            explicitManifest = argv[++i];
        }
    }

    std::wcout << L"[PocketWinShell] Booted as Windows shell replacement.\n";
    std::wcout << L"[PocketWinShell] Waiting for launch manifest...\n";

    std::wstring manifestPath = WaitForManifest(explicitManifest, dryRun ? 2 : 30);
    if (manifestPath.empty()) {
        std::wcerr << L"[PocketWinShell] Timed out waiting for _launch.json. Launching fallback cmd.exe.\n";
        if (!dryRun) LaunchRecoveryCmd();
        return 2;
    }

    std::string rawJson = ReadAllBytes(manifestPath);
    pocketwin::ParseResult parsed = pocketwin::ParseLaunchManifestJson(rawJson);
    if (!parsed.ok) {
        std::wcerr << L"[PocketWinShell] Invalid manifest (" << manifestPath << L"): " << parsed.error << L"\n";
        if (!dryRun) LaunchRecoveryCmd();
        return 3;
    }

    const auto& m = parsed.manifest;
    std::wstring cmdLine = pocketwin::BuildProcessCommandLine(m.exePath, m.args);
    std::wcout << L"[PocketWinShell] Launching: " << cmdLine << L"\n";

    if (dryRun) {
        std::wcout << L"[PocketWinShell] --dry-run active; skipping CreateProcessW and shutdown.\n";
        return 0;
    }

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi{};
    const wchar_t* workDir = m.workingDir.empty() ? nullptr : m.workingDir.c_str();

    if (!CreateProcessW(nullptr, cmdLine.data(), nullptr, nullptr, FALSE,
                        CREATE_UNICODE_ENVIRONMENT, nullptr, workDir, &si, &pi)) {
        DWORD err = GetLastError();
        std::wcerr << L"[PocketWinShell] CreateProcessW failed with error " << err << L"\n";
        if (m.debugShell) LaunchRecoveryCmd();
        return 4;
    }

    WaitForSingleObject(pi.hProcess, INFINITE);
    DWORD exitCode = 0;
    GetExitCodeProcess(pi.hProcess, &exitCode);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);

    std::wcout << L"[PocketWinShell] Target exited with code " << exitCode << L"\n";

    if (m.debugShell) {
        LaunchRecoveryCmd();
    } else if (m.autoShutdown) {
        TriggerPowerOff();
    }

    return static_cast<int>(exitCode);
}
