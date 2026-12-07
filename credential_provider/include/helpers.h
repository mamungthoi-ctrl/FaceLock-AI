#pragma once

#include <windows.h>
#include <credentialprovider.h>
#include <ntsecapi.h>
#include <string>
#include <vector>

namespace facelock {

// Global DLL COM reference counter helpers
void DllAddRef();
void DllRelease();

// Securely zero and clear a std::wstring containing sensitive secrets
void SecureClearString(std::wstring& secret);

// UTF-8 <-> UTF-16 conversion helpers
std::string WideToUtf8(const std::wstring& w);
std::wstring Utf8ToWide(const std::string& s);

// Decode Base64 + decrypt Windows DPAPI blob using SID-bound SHA-256 entropy
// Returns UTF-16LE Windows password into outPassword (caller must call SecureClearString!).
HRESULT DecryptVaultPassword(
    const std::string& dpapiBase64,
    const std::wstring& userSid,
    std::wstring& outPassword
);

// Official Microsoft KERB_INTERACTIVE_UNLOCK_LOGON serializer for Winlogon / LSA
HRESULT RetrieveNegotiateAuthPackage(ULONG* pulAuthPackage);

HRESULT KerbInteractiveUnlockLogonInit(
    PCWSTR pwzDomain,
    PCWSTR pwzUsername,
    PCWSTR pwzPassword,
    CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus,
    KERB_INTERACTIVE_UNLOCK_LOGON* pkiul
);

HRESULT KerbInteractiveUnlockLogonPack(
    const KERB_INTERACTIVE_UNLOCK_LOGON& rkiulIn,
    BYTE** prgb,
    DWORD* pcb
);

// Field descriptor copy helper
HRESULT FieldDescriptorCopy(
    const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR& rcpfd,
    CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR* pcpfd
);

}  // namespace facelock
