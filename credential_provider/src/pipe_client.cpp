#include "pipe_client.h"
#include "guid.h"
#include "helpers.h"

#include <bcrypt.h>

#include <sstream>
#include <string>
#include <vector>

namespace facelock {

namespace {

constexpr size_t kMaxPipeResponseBytes = 32768;

void SecureWipeAscii(std::string& s) {
    if (!s.empty()) {
        SecureZeroMemory(s.data(), s.size());
        s.clear();
    }
}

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

std::string GenerateRandomNonceHex() {
    BYTE raw[16]{};
    NTSTATUS st = BCryptGenRandom(nullptr, raw, sizeof(raw), BCRYPT_USE_SYSTEM_PREFERRED_RNG);
    if (st != 0) {
        // Fallback entropy if CNG RNG fails (should never happen on Windows 10/11)
        ULONGLONG t = GetTickCount64();
        DWORD pid = GetCurrentProcessId();
        memcpy(raw, &t, sizeof(t));
        memcpy(raw + 8, &pid, sizeof(pid));
    }
    static constexpr char kHex[] = "0123456789abcdef";
    std::string out;
    out.reserve(32);
    for (BYTE b : raw) {
        out.push_back(kHex[(b >> 4) & 0x0F]);
        out.push_back(kHex[b & 0x0F]);
    }
    SecureZeroMemory(raw, sizeof(raw));
    return out;
}

bool VerifyPipeServerIsPrivileged(HANDLE hPipe) {
    ULONG serverPid = 0;
    if (!GetNamedPipeServerProcessId(hPipe, &serverPid) || serverPid == 0) {
        return false;
    }

    HANDLE hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, serverPid);
    if (!hProc) {
        return false;
    }

    HANDLE hTok = nullptr;
    BOOL okTok = OpenProcessToken(hProc, TOKEN_QUERY, &hTok);
    CloseHandle(hProc);
    if (!okTok || !hTok) {
        return false;
    }

    bool trusted = false;
    DWORD needed = 0;
    GetTokenInformation(hTok, TokenUser, nullptr, 0, &needed);
    if (needed > 0 && needed < 4096) {
        std::vector<BYTE> buf(needed);
        if (GetTokenInformation(hTok, TokenUser, buf.data(), needed, &needed)) {
            auto* pUser = reinterpret_cast<TOKEN_USER*>(buf.data());
            if (pUser && pUser->User.Sid && IsWellKnownSid(pUser->User.Sid, WinLocalSystemSid)) {
                trusted = true;
            }
        }
    }

    // Also allow elevated Built-in Administrators (for admin dev/testing mode)
    if (!trusted) {
        BYTE adminSidBuf[SECURITY_MAX_SID_SIZE]{};
        DWORD cbSid = sizeof(adminSidBuf);
        if (CreateWellKnownSid(WinBuiltinAdministratorsSid, nullptr, adminSidBuf, &cbSid)) {
            BOOL isAdminMember = FALSE;
            if (CheckTokenMembership(hTok, adminSidBuf, &isAdminMember) && isAdminMember) {
                trusted = true;
            }
        }
    }

    CloseHandle(hTok);
    return trusted;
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

enum class PipeStatus {
    Ok,
    ConnectFailed,
    UntrustedServer,
    IoFailed,
};

PipeStatus TransactPipeJson(const std::string& reqJson, std::string& outRespJson, DWORD waitMs) {
    WaitNamedPipeW(FACELOCK_PIPE_NAME, waitMs);
    // SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS strictly prevents pipe impersonation of LogonUI/SYSTEM!
    HANDLE hPipe = CreateFileW(
        FACELOCK_PIPE_NAME,
        GENERIC_READ | GENERIC_WRITE,
        0,
        nullptr,
        OPEN_EXISTING,
        SECURITY_SQOS_PRESENT | SECURITY_ANONYMOUS,
        nullptr
    );
    if (hPipe == INVALID_HANDLE_VALUE) {
        return PipeStatus::ConnectFailed;
    }

    // Verify server PID belongs to NT AUTHORITY\SYSTEM (or Built-in Administrators) before sending anything!
    if (!VerifyPipeServerIsPrivileged(hPipe)) {
        CloseHandle(hPipe);
        return PipeStatus::UntrustedServer;
    }

    std::string line = reqJson + "\n";
    DWORD written = 0;
    BOOL okW = WriteFile(hPipe, line.data(), static_cast<DWORD>(line.size()), &written, nullptr);
    if (!okW) {
        CloseHandle(hPipe);
        return PipeStatus::IoFailed;
    }

    outRespJson.clear();
    char buf[4096];
    DWORD read = 0;
    while (ReadFile(hPipe, buf, sizeof(buf), &read, nullptr) && read > 0) {
        if (outRespJson.size() + read > kMaxPipeResponseBytes) {
            SecureZeroMemory(buf, sizeof(buf));
            SecureWipeAscii(outRespJson);
            CloseHandle(hPipe);
            return PipeStatus::IoFailed;
        }
        outRespJson.append(buf, read);
        if (outRespJson.find('\n') != std::string::npos) {
            break;
        }
    }
    SecureZeroMemory(buf, sizeof(buf));
    CloseHandle(hPipe);
    return outRespJson.empty() ? PipeStatus::IoFailed : PipeStatus::Ok;
}

}  // namespace

FaceScanResult RequestFaceScan(
    const std::wstring& userSid,
    const std::wstring& username,
    int timeoutSeconds,
    const std::string& challenge
) {
    FaceScanResult res;
    const std::string nonce = GenerateRandomNonceHex();

    std::ostringstream oss;
    oss << "{\"cmd\":\"scan\",\"sid\":\"" << EscapeJson(WideToUtf8(userSid))
        << "\",\"username\":\"" << EscapeJson(WideToUtf8(username))
        << "\",\"timeout\":" << timeoutSeconds
        << ",\"nonce\":\"" << nonce << "\"";
    if (!challenge.empty()) {
        oss << ",\"challenge\":\"" << EscapeJson(challenge) << "\"";
    }
    oss << "}";

    std::string resp;
    PipeStatus st = TransactPipeJson(oss.str(), resp, 1500);
    if (st == PipeStatus::UntrustedServer) {
        res.ok = false;
        res.verified = false;
        res.reason = L"Cảnh báo bảo mật: Từ chối dịch vụ Named Pipe không phải SYSTEM!";
        return res;
    }
    if (st != PipeStatus::Ok) {
        res.ok = false;
        res.verified = false;
        res.reason = L"Không kết nối được FaceLock Service — Hãy nhập mật khẩu Windows.";
        return res;
    }

    const std::string respNonce = ExtractJsonString(resp, "nonce");
    res.ok = ExtractJsonBool(resp, "ok", false);
    res.verified = ExtractJsonBool(resp, "verified", false);
    res.empty_timeout = ExtractJsonBool(resp, "empty_timeout", false);
    res.confidence = ExtractJsonInt(resp, "confidence", 0);
    res.domain = Utf8ToWide(ExtractJsonString(resp, "domain"));
    res.username = Utf8ToWide(ExtractJsonString(resp, "username"));
    res.dpapi_b64 = ExtractJsonString(resp, "dpapi_b64");
    res.reason = Utf8ToWide(ExtractJsonString(resp, "reason"));
    SecureWipeAscii(resp);

    // Anti-replay cryptographic nonce verification: reject verified responses with mismatched nonce!
    if (res.verified && respNonce != nonce) {
        SecureWipeAscii(res.dpapi_b64);
        res.ok = false;
        res.verified = false;
        res.reason = L"Cảnh báo bảo mật: Sai mã phiên chống phát lại (nonce)!";
    }
    return res;
}

void RequestCancelFaceScan() {
    std::string ignored;
    TransactPipeJson("{\"cmd\":\"cancel\"}", ignored, 250);
    SecureWipeAscii(ignored);
}

}  // namespace facelock
