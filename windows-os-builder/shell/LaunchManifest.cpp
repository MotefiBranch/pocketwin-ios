#include "LaunchManifest.h"

#include <windows.h>
#include <cctype>
#include <cstdlib>

namespace pocketwin {
namespace {

std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return L"";
    int len = MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), nullptr, 0);
    if (len <= 0) return L"";
    std::wstring out(static_cast<size_t>(len), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), static_cast<int>(s.size()), out.data(), len);
    return out;
}

void SkipWhitespace(const std::string& s, size_t& pos) {
    while (pos < s.size() && std::isspace(static_cast<unsigned char>(s[pos]))) {
        ++pos;
    }
}

bool ParseJsonString(const std::string& s, size_t& pos, std::string& out) {
    SkipWhitespace(s, pos);
    if (pos >= s.size() || s[pos] != '"') return false;
    ++pos;
    out.clear();
    while (pos < s.size()) {
        char c = s[pos++];
        if (c == '"') return true;
        if (c == '\\') {
            if (pos >= s.size()) return false;
            char esc = s[pos++];
            switch (esc) {
                case '"': out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case '/': out.push_back('/'); break;
                case 'b': out.push_back('\b'); break;
                case 'f': out.push_back('\f'); break;
                case 'n': out.push_back('\n'); break;
                case 'r': out.push_back('\r'); break;
                case 't': out.push_back('\t'); break;
                case 'u': {
                    if (pos + 4 > s.size()) return false;
                    unsigned int cp = std::strtoul(s.substr(pos, 4).c_str(), nullptr, 16);
                    pos += 4;
                    if (cp < 0x80) {
                        out.push_back(static_cast<char>(cp));
                    } else if (cp < 0x800) {
                        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
                        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
                    } else {
                        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
                        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
                        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
                    }
                    break;
                }
                default: return false;
            }
        } else {
            out.push_back(c);
        }
    }
    return false;
}

bool SkipJsonValue(const std::string& s, size_t& pos) {
    SkipWhitespace(s, pos);
    if (pos >= s.size()) return false;
    char c = s[pos];
    if (c == '"') {
        std::string dummy;
        return ParseJsonString(s, pos, dummy);
    }
    if (c == '{') {
        ++pos;
        SkipWhitespace(s, pos);
        if (pos < s.size() && s[pos] == '}') { ++pos; return true; }
        while (pos < s.size()) {
            std::string key;
            if (!ParseJsonString(s, pos, key)) return false;
            SkipWhitespace(s, pos);
            if (pos >= s.size() || s[pos] != ':') return false;
            ++pos;
            if (!SkipJsonValue(s, pos)) return false;
            SkipWhitespace(s, pos);
            if (pos < s.size() && s[pos] == ',') { ++pos; continue; }
            if (pos < s.size() && s[pos] == '}') { ++pos; return true; }
            return false;
        }
        return false;
    }
    if (c == '[') {
        ++pos;
        SkipWhitespace(s, pos);
        if (pos < s.size() && s[pos] == ']') { ++pos; return true; }
        while (pos < s.size()) {
            if (!SkipJsonValue(s, pos)) return false;
            SkipWhitespace(s, pos);
            if (pos < s.size() && s[pos] == ',') { ++pos; continue; }
            if (pos < s.size() && s[pos] == ']') { ++pos; return true; }
            return false;
        }
        return false;
    }
    while (pos < s.size() && s[pos] != ',' && s[pos] != '}' && s[pos] != ']' &&
           !std::isspace(static_cast<unsigned char>(s[pos]))) {
        ++pos;
    }
    return true;
}

bool ParseJsonBool(const std::string& s, size_t& pos, bool& out) {
    SkipWhitespace(s, pos);
    if (s.compare(pos, 4, "true") == 0) {
        pos += 4;
        out = true;
        return true;
    }
    if (s.compare(pos, 5, "false") == 0) {
        pos += 5;
        out = false;
        return true;
    }
    return false;
}

bool ParseJsonInt(const std::string& s, size_t& pos, int& out) {
    SkipWhitespace(s, pos);
    if (pos >= s.size()) return false;
    const char* start = s.c_str() + pos;
    char* end = nullptr;
    long val = std::strtol(start, &end, 10);
    if (end == start) return false;
    pos += static_cast<size_t>(end - start);
    out = static_cast<int>(val);
    return true;
}

}  // namespace

std::wstring InferWorkingDirectory(const std::wstring& exePath) {
    size_t pos = exePath.find_last_of(L"\\/");
    if (pos == std::wstring::npos || pos == 0) return L"";
    return exePath.substr(0, pos);
}

std::wstring BuildProcessCommandLine(const std::wstring& exePath, const std::wstring& args) {
    std::wstring cmd = L"\"" + exePath + L"\"";
    if (!args.empty()) {
        cmd += L" ";
        cmd += args;
    }
    return cmd;
}

ParseResult ParseLaunchManifestJson(const std::string& utf8Json) {
    ParseResult result;
    size_t pos = 0;
    // Strip optional UTF-8 BOM
    if (utf8Json.size() >= 3 &&
        static_cast<unsigned char>(utf8Json[0]) == 0xEF &&
        static_cast<unsigned char>(utf8Json[1]) == 0xBB &&
        static_cast<unsigned char>(utf8Json[2]) == 0xBF) {
        pos = 3;
    }
    SkipWhitespace(utf8Json, pos);
    if (pos >= utf8Json.size() || utf8Json[pos] != '{') {
        result.error = L"Manifest JSON must start with '{'.";
        return result;
    }
    ++pos;
    SkipWhitespace(utf8Json, pos);
    if (pos < utf8Json.size() && utf8Json[pos] == '}') {
        result.error = L"Manifest JSON is empty; missing 'exePath'.";
        return result;
    }

    while (pos < utf8Json.size()) {
        std::string key;
        if (!ParseJsonString(utf8Json, pos, key)) {
            result.error = L"Invalid JSON key in manifest.";
            return result;
        }
        SkipWhitespace(utf8Json, pos);
        if (pos >= utf8Json.size() || utf8Json[pos] != ':') {
            result.error = L"Expected ':' after key.";
            return result;
        }
        ++pos;
        SkipWhitespace(utf8Json, pos);

        if (key == "exePath" || key == "workingDir" || key == "args" ||
            key == "sharedDrive" || key == "webdavUrl") {
            std::string val;
            if (!ParseJsonString(utf8Json, pos, val)) {
                result.error = L"Expected string value for '" + Utf8ToWide(key) + L"'.";
                return result;
            }
            std::wstring wideVal = Utf8ToWide(val);
            if (key == "exePath") result.manifest.exePath = wideVal;
            else if (key == "workingDir") result.manifest.workingDir = wideVal;
            else if (key == "args") result.manifest.args = wideVal;
            else if (key == "sharedDrive") result.manifest.sharedDrive = wideVal;
            else if (key == "webdavUrl") result.manifest.webdavUrl = wideVal;
        } else if (key == "autoShutdown" || key == "debugShell") {
            bool b = false;
            if (!ParseJsonBool(utf8Json, pos, b)) {
                result.error = L"Expected boolean value for '" + Utf8ToWide(key) + L"'.";
                return result;
            }
            if (key == "autoShutdown") result.manifest.autoShutdown = b;
            else result.manifest.debugShell = b;
        } else if (key == "waitTimeoutSec") {
            int n = 30;
            if (!ParseJsonInt(utf8Json, pos, n)) {
                result.error = L"Expected integer value for 'waitTimeoutSec'.";
                return result;
            }
            result.manifest.waitTimeoutSec = n > 0 ? n : 30;
        } else {
            if (!SkipJsonValue(utf8Json, pos)) {
                result.error = L"Invalid value for unknown key '" + Utf8ToWide(key) + L"'.";
                return result;
            }
        }

        SkipWhitespace(utf8Json, pos);
        if (pos < utf8Json.size() && utf8Json[pos] == ',') {
            ++pos;
            continue;
        }
        if (pos < utf8Json.size() && utf8Json[pos] == '}') {
            ++pos;
            break;
        }
        result.error = L"Unexpected token in JSON object.";
        return result;
    }

    if (result.manifest.exePath.empty()) {
        result.error = L"Manifest must specify non-empty 'exePath'.";
        return result;
    }
    if (result.manifest.workingDir.empty()) {
        result.manifest.workingDir = InferWorkingDirectory(result.manifest.exePath);
    }

    result.ok = true;
    return result;
}

}  // namespace pocketwin
