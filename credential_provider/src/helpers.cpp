#define WIN32_NO_STATUS
#define SECURITY_WIN32
#include <windows.h>
#undef WIN32_NO_STATUS
#include <ntstatus.h>

#include <bcrypt.h>
#include <credentialprovider.h>
#include <ntsecapi.h>
#include <shlwapi.h>
#include <sspi.h>
#include <strsafe.h>
#include <wincrypt.h>

#include <algorithm>
#include <cctype>
#include <cstring>
#include <string>
#include <vector>

#include "guid.h"
#include "helpers.h"

namespace facelock {

void SecureClearString(std::wstring& secret) {
    if (!secret.empty()) {
        SecureZeroMemory(secret.data(), secret.size() * sizeof(wchar_t));
        secret.clear();
    }
}

std::string WideToUtf8(const std::wstring& w) {
    if (w.empty()) return {};
    int needed = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return {};
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, w.c_str(), static_cast<int>(w.size()), out.data(), needed, nullptr, nullptr);
    return out;
}

std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return {};
    int needed = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), nullptr, 0);
    if (needed <= 0) return {};
    std::wstring out(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.c_str(), static_cast<int>(s.size()), out.data(), needed);
    return out;
}

namespace {

HRESULT ComputeSha256(const std::string& input, std::vector<BYTE>& outDigest) {
    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    NTSTATUS status = BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, 0);
    if (status != STATUS_SUCCESS) return E_FAIL;

    DWORD hashLen = 0;
    DWORD cbData = 0;
    status = BCryptGetProperty(hAlg, BCRYPT_HASH_LENGTH, reinterpret_cast<PUCHAR>(&hashLen), sizeof(hashLen), &cbData, 0);
    if (status != STATUS_SUCCESS || hashLen == 0) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        return E_FAIL;
    }

    outDigest.assign(hashLen, 0);
    status = BCryptCreateHash(hAlg, &hHash, nullptr, 0, nullptr, 0, 0);
    if (status == STATUS_SUCCESS) {
        status = BCryptHashData(
            hHash,
            const_cast<PUCHAR>(reinterpret_cast<const BYTE*>(input.data())),
            static_cast<ULONG>(input.size()),
            0
        );
        if (status == STATUS_SUCCESS) {
            status = BCryptFinishHash(hHash, outDigest.data(), hashLen, 0);
        }
        BCryptDestroyHash(hHash);
    }
    BCryptCloseAlgorithmProvider(hAlg, 0);
    return (status == STATUS_SUCCESS) ? S_OK : E_FAIL;
}

HRESULT UnicodeStringInitWithString(PCWSTR pwz, UNICODE_STRING* pus) {
    if (!pwz || !pus) return E_INVALIDARG;
    size_t cch = wcslen(pwz);
    if (cch > 32766) return E_INVALIDARG;
    pus->Length = static_cast<USHORT>(cch * sizeof(wchar_t));
    pus->MaximumLength = static_cast<USHORT>((cch + 1) * sizeof(wchar_t));
    pus->Buffer = const_cast<PWSTR>(pwz);
    return S_OK;
}

BYTE* PackUnicodeString(
    const UNICODE_STRING& rus,
    BYTE* pbBase,
    BYTE* pbCursor,
    UNICODE_STRING* pusOut
) {
    pusOut->Length = rus.Length;
    pusOut->MaximumLength = rus.Length;
    if (rus.Length > 0 && rus.Buffer != nullptr) {
        std::memcpy(pbCursor, rus.Buffer, rus.Length);
        // Microsoft Credential Provider convention: offset pointer relative to struct start
        pusOut->Buffer = reinterpret_cast<PWSTR>(static_cast<ULONG_PTR>(pbCursor - pbBase));
        return pbCursor + rus.Length;
    }
    pusOut->Buffer = nullptr;
    return pbCursor;
}

}  // namespace

HRESULT DecryptVaultPassword(
    const std::string& dpapiBase64,
    const std::wstring& userSid,
    std::wstring& outPassword
) {
    SecureClearString(outPassword);
    if (dpapiBase64.empty() || userSid.empty()) {
        return E_INVALIDARG;
    }

    // 1. Decode Base64
    DWORD cbCipher = 0;
    if (!CryptStringToBinaryA(
            dpapiBase64.c_str(),
            static_cast<DWORD>(dpapiBase64.size()),
            CRYPT_STRING_BASE64,
            nullptr,
            &cbCipher,
            nullptr,
            nullptr
        )) {
        return HRESULT_FROM_WIN32(GetLastError());
    }
    std::vector<BYTE> cipher(cbCipher);
    if (!CryptStringToBinaryA(
            dpapiBase64.c_str(),
            static_cast<DWORD>(dpapiBase64.size()),
            CRYPT_STRING_BASE64,
            cipher.data(),
            &cbCipher,
            nullptr,
            nullptr
        )) {
        return HRESULT_FROM_WIN32(GetLastError());
    }

    // 2. Build identical SID-bound SHA-256 entropy as Python cred_vault.py
    std::string sidUtf8 = WideToUtf8(userSid);
    std::transform(sidUtf8.begin(), sidUtf8.end(), sidUtf8.begin(), [](unsigned char c) {
        return static_cast<char>(std::toupper(c));
    });
    std::string preimage = std::string(FACELOCK_ENTROPY_PREFIX) + sidUtf8;
    std::vector<BYTE> entropy;
    HRESULT hr = ComputeSha256(preimage, entropy);
    if (FAILED(hr)) return hr;

    // 3. Decrypt via Windows DPAPI
    DATA_BLOB inBlob{cbCipher, cipher.data()};
    DATA_BLOB entBlob{static_cast<DWORD>(entropy.size()), entropy.data()};
    DATA_BLOB outBlob{};
    BOOL decOk = CryptUnprotectData(&inBlob, nullptr, &entBlob, nullptr, nullptr, CRYPTPROTECT_UI_FORBIDDEN, &outBlob);
    DWORD decErr = decOk ? 0 : GetLastError();

    // Immediately wipe intermediate cipher, SID entropy & preimage buffers from RAM
    if (!cipher.empty()) SecureZeroMemory(cipher.data(), cipher.size());
    if (!entropy.empty()) SecureZeroMemory(entropy.data(), entropy.size());
    if (!preimage.empty()) SecureZeroMemory(preimage.data(), preimage.size());

    if (!decOk) {
        return HRESULT_FROM_WIN32(decErr);
    }

    // Password was stored as UTF-16LE bytes
    if (outBlob.pbData && outBlob.cbData >= sizeof(wchar_t) && (outBlob.cbData % sizeof(wchar_t) == 0)) {
        size_t wlen = outBlob.cbData / sizeof(wchar_t);
        outPassword.assign(reinterpret_cast<const wchar_t*>(outBlob.pbData), wlen);
    }

    if (outBlob.pbData) {
        SecureZeroMemory(outBlob.pbData, outBlob.cbData);
        LocalFree(outBlob.pbData);
    }
    return outPassword.empty() ? E_FAIL : S_OK;
}

HRESULT RetrieveNegotiateAuthPackage(ULONG* pulAuthPackage) {
    if (!pulAuthPackage) return E_INVALIDARG;
    *pulAuthPackage = 0;

    HANDLE hLsa = nullptr;
    NTSTATUS status = LsaConnectUntrusted(&hLsa);
    if (status != STATUS_SUCCESS) {
        return HRESULT_FROM_NT(status);
    }

    // NEGOSSP_NAME_A ("Negotiate") selects Windows Kerberos/NTLM Negotiate auth package
    static constexpr char pkgName[] = "Negotiate";
    LSA_STRING lsaPkg{};
    lsaPkg.Buffer = const_cast<PCHAR>(pkgName);
    lsaPkg.Length = static_cast<USHORT>(sizeof(pkgName) - 1);
    lsaPkg.MaximumLength = static_cast<USHORT>(sizeof(pkgName));

    ULONG authPkg = 0;
    status = LsaLookupAuthenticationPackage(hLsa, &lsaPkg, &authPkg);
    LsaDeregisterLogonProcess(hLsa);
    if (status != STATUS_SUCCESS) {
        return HRESULT_FROM_NT(status);
    }
    *pulAuthPackage = authPkg;
    return S_OK;
}

HRESULT KerbInteractiveUnlockLogonInit(
    PCWSTR pwzDomain,
    PCWSTR pwzUsername,
    PCWSTR pwzPassword,
    CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus,
    KERB_INTERACTIVE_UNLOCK_LOGON* pkiul
) {
    if (!pkiul) return E_INVALIDARG;
    ZeroMemory(pkiul, sizeof(*pkiul));

    KERB_INTERACTIVE_LOGON* pkil = &pkiul->Logon;
    pkil->MessageType = (cpus == CPUS_UNLOCK_WORKSTATION)
                            ? KerbWorkstationUnlockLogon
                            : KerbInteractiveLogon;

    HRESULT hr = UnicodeStringInitWithString(pwzDomain ? pwzDomain : L"", &pkil->LogonDomainName);
    if (SUCCEEDED(hr)) {
        hr = UnicodeStringInitWithString(pwzUsername ? pwzUsername : L"", &pkil->UserName);
    }
    if (SUCCEEDED(hr)) {
        hr = UnicodeStringInitWithString(pwzPassword ? pwzPassword : L"", &pkil->Password);
    }
    return hr;
}

HRESULT KerbInteractiveUnlockLogonPack(
    const KERB_INTERACTIVE_UNLOCK_LOGON& rkiulIn,
    BYTE** prgb,
    DWORD* pcb
) {
    if (!prgb || !pcb) return E_INVALIDARG;
    *prgb = nullptr;
    *pcb = 0;

    const KERB_INTERACTIVE_LOGON& rkil = rkiulIn.Logon;
    DWORD cbTotal = static_cast<DWORD>(
        sizeof(KERB_INTERACTIVE_UNLOCK_LOGON) +
        rkil.LogonDomainName.Length +
        rkil.UserName.Length +
        rkil.Password.Length
    );

    BYTE* pb = static_cast<BYTE*>(CoTaskMemAlloc(cbTotal));
    if (!pb) return E_OUTOFMEMORY;
    ZeroMemory(pb, cbTotal);

    auto* pOut = reinterpret_cast<KERB_INTERACTIVE_UNLOCK_LOGON*>(pb);
    pOut->Logon.MessageType = rkil.MessageType;
    pOut->LogonId = rkiulIn.LogonId;

    BYTE* cursor = pb + sizeof(KERB_INTERACTIVE_UNLOCK_LOGON);
    cursor = PackUnicodeString(rkil.LogonDomainName, pb, cursor, &pOut->Logon.LogonDomainName);
    cursor = PackUnicodeString(rkil.UserName, pb, cursor, &pOut->Logon.UserName);
    PackUnicodeString(rkil.Password, pb, cursor, &pOut->Logon.Password);

    *prgb = pb;
    *pcb = cbTotal;
    return S_OK;
}

HRESULT FieldDescriptorCopy(
    const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR& rcpfd,
    CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR* pcpfd
) {
    if (!pcpfd) return E_INVALIDARG;
    pcpfd->dwFieldID = rcpfd.dwFieldID;
    pcpfd->cpft = rcpfd.cpft;
    pcpfd->guidFieldType = rcpfd.guidFieldType;
    pcpfd->pszLabel = nullptr;
    if (rcpfd.pszLabel) {
        return SHStrDupW(rcpfd.pszLabel, &pcpfd->pszLabel);
    }
    return S_OK;
}

}  // namespace facelock
