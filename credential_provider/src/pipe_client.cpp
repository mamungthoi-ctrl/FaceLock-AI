#include "pipe_client.h"
#include "guid.h"
#include "helpers.h"

#include <sstream>
#include <string>

namespace facelock {

namespace {

std::string EscapeJson(const std::string& in) {
    std::string out;
    out.reserve(in.size() + 8);
    for (char c : in) {
        switch (c) {
            case '\\': out += "\\\\"; break;
            case '"':  out += "\\\""; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            default:   out.push_back(c); break;
        }
    }
    return out;
}

bool ExtractJsonBool(const std::string& json, const std::string& key, bool defVal = false) {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return defVal;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return defVal;
    pos = json.find_first_not_of(" \t\r\n", pos + 1);
    if (pos == std::string::npos) return defVal;
    if (json.compare(pos, 4, "true") == 0) return true;
    if (json.compare(pos, 5, "false") == 0) return false;
    return defVal;
}

int ExtractJsonInt(const std::string& json, const std::string& key, int defVal = 0) {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return defVal;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return defVal;
    pos = json.find_first_not_of(" \t\r\n", pos + 1);
    if (pos == std::string::npos) return defVal;
    try {
        return std::stoi(json.substr(pos));
    } catch (...) {
        return defVal;
    }
}

std::string ExtractJsonString(const std::string& json, const std::string& key) {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return {};
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return {};
    pos = json.find('"', pos + 1);
    if (pos == std::string::npos) return {};
    ++pos;

    std::string out;
    while (pos < json.size()) {
        char c = json[pos++];
        if (c == '\\' && pos < json.size()) {
            char next = json[pos++];
            switch (next) {
                case '"':  out.push_back('"'); break;
                case '\\': out.push_back('\\'); break;
                case 'n':  out.push_back('\n'); break;
                case 'r':  out.push_back('\r'); break;
                case 't':  out.push_back('\t'); break;
                default:   out.push_back(next); break;
            }
        } else if (c == '"') {
            break;
        } else {
            out.push_back(c);
        }
    }
    return out;
}

bool TransactPipeJson(const std::string& reqJson, std::string& outRespJson, DWORD waitMs) {
    WaitNamedPipeW(FACELOCK_PIPE_NAME, waitMs);
    HANDLE hPipe = CreateFileW(
        FACELOCK_PIPE_NAME,
        GENERIC_READ | GENERIC_WRITE,
        0,
        nullptr,
        OPEN_EXISTING,
        0,
        nullptr
    );
    if (hPipe == INVALID_HANDLE_VALUE) {
        return false;
    }

    std::string line = reqJson + "\n";
    DWORD written = 0;
    BOOL okW = WriteFile(hPipe, line.data(), static_cast<DWORD>(line.size()), &written, nullptr);
    if (!okW) {
        CloseHandle(hPipe);
        return false;
    }

    outRespJson.clear();
    char buf[4096];
    DWORD read = 0;
    while (ReadFile(hPipe, buf, sizeof(buf), &read, nullptr) && read > 0) {
        outRespJson.append(buf, read);
        if (outRespJson.find('\n') != std::string::npos) {
            break;
        }
    }
    CloseHandle(hPipe);
    return !outRespJson.empty();
}

}  // namespace

FaceScanResult RequestFaceScan(
    const std::wstring& userSid,
    const std::wstring& username,
    int timeoutSeconds
) {
    FaceScanResult res;
    std::ostringstream oss;
    oss << "{\"cmd\":\"scan\",\"sid\":\"" << EscapeJson(WideToUtf8(userSid))
        << "\",\"username\":\"" << EscapeJson(WideToUtf8(username))
        << "\",\"timeout\":" << timeoutSeconds << "}";

    std::string resp;
    if (!TransactPipeJson(oss.str(), resp, 1500)) {
        res.ok = false;
        res.verified = false;
        res.reason = L"Không kết nối được FaceLock Service — Hãy nhập mật khẩu Windows.";
        return res;
    }

    res.ok = ExtractJsonBool(resp, "ok", false);
    res.verified = ExtractJsonBool(resp, "verified", false);
    res.confidence = ExtractJsonInt(resp, "confidence", 0);
    res.domain = Utf8ToWide(ExtractJsonString(resp, "domain"));
    res.username = Utf8ToWide(ExtractJsonString(resp, "username"));
    res.dpapi_b64 = ExtractJsonString(resp, "dpapi_b64");
    res.reason = Utf8ToWide(ExtractJsonString(resp, "reason"));
    return res;
}

void RequestCancelFaceScan() {
    std::string ignored;
    TransactPipeJson("{\"cmd\":\"cancel\"}", ignored, 250);
}

}  // namespace facelock
