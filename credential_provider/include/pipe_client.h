#pragma once

#include <windows.h>
#include <string>

namespace facelock {

struct FaceScanResult {
    bool ok = false;
    bool verified = false;
    bool empty_timeout = false;
    int confidence = 0;
    std::wstring domain;
    std::wstring username;
    std::string dpapi_b64;
    std::wstring reason;
};

// Synchronously request an on-demand biometric scan over \\.\pipe\FaceLockAuthPipe.
// Safe to call from a background worker thread; never blocks LogonUI main thread.
FaceScanResult RequestFaceScan(
    const std::wstring& userSid,
    const std::wstring& username,
    int timeoutSeconds = 12,
    const std::string& challenge = ""
);

// Immediately signal FaceLockAuthService to cancel an active scan and shut camera OFF.
void RequestCancelFaceScan();

}  // namespace facelock
