#include "FaceLockCredential.h"
#include "FaceLockProvider.h"
#include "guid.h"
#include "helpers.h"
#include "pipe_client.h"

#include <bcrypt.h>
#include <propkey.h>
#include <shlwapi.h>
#include <strsafe.h>

namespace facelock {

namespace {

struct ActiveChallengeSpec {
    const char* id;
    const wchar_t* prompt;
};

ActiveChallengeSpec PickRandomWinLogonChallenge() {
    static constexpr ActiveChallengeSpec kChallenges[] = {
        {"turn_left",   L"FaceLock AI: Nhìn camera & XOAY RÕ MẶT SANG TRÁI..."},
        {"turn_right",  L"FaceLock AI: Nhìn camera & XOAY RÕ MẶT SANG PHẢI..."},
        {"blink_twice", L"FaceLock AI: Nhìn camera & NHÁY MẮT 2 LẦN..."},
    };
    BYTE rnd = 0;
    if (BCryptGenRandom(nullptr, &rnd, sizeof(rnd), BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0) {
        rnd = static_cast<BYTE>(GetTickCount64() & 0xFF);
    }
    return kChallenges[rnd % (sizeof(kChallenges) / sizeof(kChallenges[0]))];
}

bool IsCloudAccountDomain(const std::wstring& dom) {
    return _wcsicmp(dom.c_str(), L"MicrosoftAccount") == 0 ||
           _wcsicmp(dom.c_str(), L"AzureAD") == 0;
}

}  // namespace

FaceLockCredential::FaceLockCredential() {
    DllAddRef();
}

FaceLockCredential::~FaceLockCredential() {
    StopScanThread();
    {
        std::lock_guard<std::mutex> lock(_mutex);
        if (!_verifiedDpapiB64.empty()) {
            SecureZeroMemory(_verifiedDpapiB64.data(), _verifiedDpapiB64.size());
            _verifiedDpapiB64.clear();
        }
        _verified = false;
    }
    if (_pEvents) {
        _pEvents->Release();
        _pEvents = nullptr;
    }
    for (DWORD i = 0; i < FI_NUM_FIELDS; ++i) {
        CoTaskMemFree(_rgFieldDescriptors[i].pszLabel);
        _rgFieldDescriptors[i].pszLabel = nullptr;
    }
    DllRelease();
}

HRESULT FaceLockCredential::Initialize(
    CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus,
    const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR* rgcpfd,
    ICredentialProviderUser* pUser,
    FaceLockProvider* pOwnerProvider
) {
    if (!rgcpfd || !pUser) return E_INVALIDARG;
    _cpus = cpus;
    _pOwnerProvider = pOwnerProvider;

    for (DWORD i = 0; i < FI_NUM_FIELDS; ++i) {
        HRESULT hr = FieldDescriptorCopy(rgcpfd[i], &_rgFieldDescriptors[i]);
        if (FAILED(hr)) return hr;
    }

    PWSTR pszSid = nullptr;
    if (SUCCEEDED(pUser->GetSid(&pszSid)) && pszSid) {
        _userSid = pszSid;
        CoTaskMemFree(pszSid);
    }

    PWSTR pszQualified = nullptr;
    if (SUCCEEDED(pUser->GetStringValue(PKEY_Identity_QualifiedUserName, &pszQualified)) && pszQualified) {
        std::wstring q(pszQualified);
        CoTaskMemFree(pszQualified);
        auto slash = q.find(L'\\');
        if (slash != std::wstring::npos) {
            _domain = q.substr(0, slash);
            _username = q.substr(slash + 1);
        } else {
            _domain = L".";
            _username = q;
        }
    }
    if (_username.empty()) {
        PWSTR pszName = nullptr;
        if (SUCCEEDED(pUser->GetStringValue(PKEY_Identity_UserName, &pszName)) && pszName) {
            _username = pszName;
            CoTaskMemFree(pszName);
        }
        if (_domain.empty()) _domain = L".";
    }
    return S_OK;
}

bool FaceLockCredential::IsVerifiedReady() const {
    std::lock_guard<std::mutex> lock(_mutex);
    return _verified && !_verifiedDpapiB64.empty();
}

void FaceLockCredential::CancelActiveScan() {
    StopScanThread();
}

void FaceLockCredential::ClearOwner() {
    std::lock_guard<std::mutex> lock(_mutex);
    _pOwnerProvider = nullptr;
}

void FaceLockCredential::UpdateStatusText(const std::wstring& text) {
    {
        std::lock_guard<std::mutex> lock(_mutex);
        _statusText = text;
    }
    if (_pEvents) {
        _pEvents->SetFieldString(this, FI_STATUS, text.c_str());
    }
}

void FaceLockCredential::StartScanThread() {
    StopScanThread();
    _scanCancelled.store(false);
    _manualWakeRequested.store(false);
    _scanRunning.store(true);

    // Keep credential alive while background thread runs
    AddRef();
    _scanThread = std::thread([this]() {
        while (!_scanCancelled.load() && _selected.load()) {
            _manualWakeRequested.store(false);
            const ActiveChallengeSpec ch = PickRandomWinLogonChallenge();
            UpdateStatusText(ch.prompt);

            FaceScanResult res = RequestFaceScan(_userSid, _username, 12, ch.id);
            if (_scanCancelled.load()) {
                break;
            }

            if (res.ok && res.verified && !res.dpapi_b64.empty()) {
                {
                    std::lock_guard<std::mutex> lock(_mutex);
                    _verified = true;
                    // For Microsoft Personal Account (MicrosoftAccount\email) & Entra ID (AzureAD),
                    // preserve the exact cloud domain/email from Windows LogonUI unless vault also
                    // explicitly specifies a cloud account (never overwrite MSA with a local alias!).
                    if (IsCloudAccountDomain(_domain) && !IsCloudAccountDomain(res.domain)) {
                        _verifiedDomain = _domain;
                        _verifiedUser = _username;
                    } else if (IsCloudAccountDomain(res.domain) && !res.username.empty()) {
                        _verifiedDomain = res.domain;
                        _verifiedUser = res.username;
                    } else {
                        _verifiedDomain = res.domain.empty() ? _domain : res.domain;
                        _verifiedUser = res.username.empty() ? _username : res.username;
                    }
                    _verifiedDpapiB64 = res.dpapi_b64;
                }
                UpdateStatusText(
                    L"✓ Đã xác thực khuôn mặt (" + std::to_wstring(res.confidence) +
                    L"%) — Đang đăng nhập Windows..."
                );
                FaceLockProvider* owner = nullptr;
                {
                    std::lock_guard<std::mutex> lock(_mutex);
                    owner = _pOwnerProvider;
                }
                if (owner) {
                    owner->NotifyCredentialsChanged();
                }
                break;
            }

            std::wstring msg = res.reason.empty()
                                   ? L"Chưa xác thực được — Bấm 'Quét FaceID' để thử lại."
                                   : res.reason;
            UpdateStatusText(msg);

            // Only enter 0%-camera passive return-wake watcher after an empty-chair timeout!
            // Never auto-loop after stranger/spoof/lockout/config errors.
            if (!res.empty_timeout || !_selected.load() || _scanCancelled.load()) {
                break;
            }

            LASTINPUTINFO lii{};
            lii.cbSize = sizeof(lii);
            DWORD baselineTime = GetLastInputInfo(&lii) ? lii.dwTime : GetTickCount();
            DWORD quietSince = GetTickCount();
            bool sawQuiet = false;
            bool shouldRescan = false;

            while (!_scanCancelled.load() && _selected.load()) {
                Sleep(220);
                if (_scanCancelled.load() || !_selected.load()) {
                    break;
                }
                if (_manualWakeRequested.load()) {
                    shouldRescan = true;
                    break;
                }
                LASTINPUTINFO cur{};
                cur.cbSize = sizeof(cur);
                if (!GetLastInputInfo(&cur)) {
                    continue;
                }
                if (!sawQuiet) {
                    if (cur.dwTime != baselineTime) {
                        baselineTime = cur.dwTime;
                        quietSince = GetTickCount();
                    } else if (GetTickCount() - quietSince >= 2500) {
                        sawQuiet = true;
                    }
                } else if (cur.dwTime != baselineTime) {
                    // User returned after being away & nudged mouse or tapped a key -> wake camera!
                    shouldRescan = true;
                    break;
                }
            }

            if (!shouldRescan) {
                break;
            }
        }
        _scanRunning.store(false);
        Release();
    });
}

void FaceLockCredential::StopScanThread() {
    _scanCancelled.store(true);
    if (_scanRunning.load()) {
        RequestCancelFaceScan();
    }
    if (_scanThread.joinable()) {
        if (std::this_thread::get_id() != _scanThread.get_id()) {
            _scanThread.join();
        } else {
            _scanThread.detach();
        }
    }
}

// ---------------------------------------------------------------------------
// IUnknown
// ---------------------------------------------------------------------------
IFACEMETHODIMP_(ULONG) FaceLockCredential::AddRef() {
    return static_cast<ULONG>(++_cRef);
}

IFACEMETHODIMP_(ULONG) FaceLockCredential::Release() {
    LONG c = --_cRef;
    if (c == 0) {
        delete this;
    }
    return static_cast<ULONG>(c);
}

IFACEMETHODIMP FaceLockCredential::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_INVALIDARG;
    *ppv = nullptr;
    if (IsEqualIID(riid, IID_IUnknown) ||
        IsEqualIID(riid, IID_ICredentialProviderCredential) ||
        IsEqualIID(riid, IID_ICredentialProviderCredential2)) {
        *ppv = static_cast<ICredentialProviderCredential2*>(this);
        AddRef();
        return S_OK;
    }
    return E_NOINTERFACE;
}

// ---------------------------------------------------------------------------
// ICredentialProviderCredential2
// ---------------------------------------------------------------------------
IFACEMETHODIMP FaceLockCredential::GetUserSid(PWSTR* sid) {
    if (!sid) return E_INVALIDARG;
    *sid = nullptr;
    if (_userSid.empty()) return S_FALSE;
    return SHStrDupW(_userSid.c_str(), sid);
}

// ---------------------------------------------------------------------------
// ICredentialProviderCredential
// ---------------------------------------------------------------------------
IFACEMETHODIMP FaceLockCredential::Advise(ICredentialProviderCredentialEvents* pcpce) {
    if (_pEvents) {
        _pEvents->Release();
        _pEvents = nullptr;
    }
    if (pcpce) {
        _pEvents = pcpce;
        _pEvents->AddRef();
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::UnAdvise() {
    _selected.store(false);
    StopScanThread();
    if (_pEvents) {
        _pEvents->Release();
        _pEvents = nullptr;
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::SetSelected(BOOL* pbAutoLogon) {
    if (!pbAutoLogon) return E_INVALIDARG;
    _selected.store(true);
    *pbAutoLogon = IsVerifiedReady() ? TRUE : FALSE;
    // On-demand Apple Face ID behavior: wake camera ONLY when tile is selected!
    if (!*pbAutoLogon && !_scanRunning.load()) {
        StartScanThread();
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::SetDeselected() {
    // User switched to Password tile -> immediately cancel scan & shut camera OFF!
    _selected.store(false);
    StopScanThread();
    UpdateStatusText(L"Camera đã tắt — Chọn lại FaceLock AI để quét.");
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::GetFieldState(
    DWORD dwFieldID,
    CREDENTIAL_PROVIDER_FIELD_STATE* pcpfs,
    CREDENTIAL_PROVIDER_FIELD_INTERACTIVE_STATE* pcpfis
) {
    if (!pcpfs || !pcpfis) return E_INVALIDARG;
    *pcpfis = CPFIS_NONE;

    switch (dwFieldID) {
        case FI_TILEIMAGE:
        case FI_LABEL:
            *pcpfs = CPFS_DISPLAY_IN_BOTH;
            return S_OK;
        case FI_STATUS:
        case FI_SUBMIT_BUTTON:
            *pcpfs = CPFS_DISPLAY_IN_SELECTED_TILE;
            return S_OK;
        default:
            return E_INVALIDARG;
    }
}

IFACEMETHODIMP FaceLockCredential::GetStringValue(DWORD dwFieldID, PWSTR* ppwsz) {
    if (!ppwsz) return E_INVALIDARG;
    *ppwsz = nullptr;
    switch (dwFieldID) {
        case FI_LABEL:
            return SHStrDupW(L"FaceLock AI — Mở khóa Khuôn mặt", ppwsz);
        case FI_STATUS: {
            std::lock_guard<std::mutex> lock(_mutex);
            return SHStrDupW(_statusText.c_str(), ppwsz);
        }
        case FI_SUBMIT_BUTTON:
            return SHStrDupW(L"Quét FaceID", ppwsz);
        default:
            return E_INVALIDARG;
    }
}

IFACEMETHODIMP FaceLockCredential::GetBitmapValue(DWORD dwFieldID, HBITMAP* phbmp) {
    if (!phbmp) return E_INVALIDARG;
    *phbmp = nullptr;
    if (dwFieldID != FI_TILEIMAGE) return E_NOTIMPL;

    // Generate a crisp 64x64 32-bit BGRA FaceID icon HBITMAP in memory (no external .bmp needed)
    constexpr int W = 64;
    constexpr int H = 64;
    BITMAPINFO bmi{};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = W;
    bmi.bmiHeader.biHeight = -H;  // top-down DIB
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;

    void* pBits = nullptr;
    HBITMAP hbmp = CreateDIBSection(nullptr, &bmi, DIB_RGB_COLORS, &pBits, nullptr, 0);
    if (!hbmp || !pBits) return E_OUTOFMEMORY;

    auto* px = static_cast<DWORD*>(pBits);
    const DWORD bg = 0xFF064E3B;      // deep emerald background
    const DWORD accent = 0xFF34D399;  // bright emerald FaceID brackets
    const DWORD cyan = 0xFF38BDF8;    // cyan facial features

    for (int y = 0; y < H; ++y) {
        for (int x = 0; x < W; ++x) {
            px[y * W + x] = bg;
        }
    }

    auto setRect = [&](int x0, int y0, int x1, int y1, DWORD col) {
        for (int y = y0; y <= y1; ++y) {
            if (y < 0 || y >= H) continue;
            for (int x = x0; x <= x1; ++x) {
                if (x < 0 || x >= W) continue;
                px[y * W + x] = col;
            }
        }
    };

    // 4 FaceID corner brackets
    setRect(10, 10, 22, 13, accent); setRect(10, 10, 13, 22, accent);  // Top-Left
    setRect(41, 10, 53, 13, accent); setRect(50, 10, 53, 22, accent);  // Top-Right
    setRect(10, 50, 22, 53, accent); setRect(10, 41, 13, 53, accent);  // Bottom-Left
    setRect(41, 50, 53, 53, accent); setRect(50, 41, 53, 53, accent);  // Bottom-Right

    // Minimalist FaceID eyes, nose & smile
    setRect(22, 23, 25, 29, cyan);  // Left eye
    setRect(38, 23, 41, 29, cyan);  // Right eye
    setRect(31, 24, 33, 36, cyan);  // Nose
    setRect(24, 41, 39, 44, cyan);  // Smile base
    setRect(22, 39, 25, 42, cyan);  // Smile left curve
    setRect(38, 39, 41, 42, cyan);  // Smile right curve

    *phbmp = hbmp;
    return S_OK;
}

IFACEMETHODIMP FaceLockCredential::GetCheckboxValue(DWORD, BOOL*, PWSTR*) {
    return E_NOTIMPL;
}

IFACEMETHODIMP FaceLockCredential::GetComboBoxValueCount(DWORD, DWORD*, DWORD*) {
    return E_NOTIMPL;
}

IFACEMETHODIMP FaceLockCredential::GetComboBoxValueAt(DWORD, DWORD, PWSTR*) {
    return E_NOTIMPL;
}

IFACEMETHODIMP FaceLockCredential::GetSubmitButtonValue(DWORD dwFieldID, DWORD* pdwAdjacentTo) {
    if (dwFieldID == FI_SUBMIT_BUTTON && pdwAdjacentTo) {
        *pdwAdjacentTo = FI_STATUS;
        return S_OK;
    }
    return E_INVALIDARG;
}

IFACEMETHODIMP FaceLockCredential::SetStringValue(DWORD, PCWSTR) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::SetCheckboxValue(DWORD, BOOL) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::SetComboBoxSelectedValue(DWORD, DWORD) { return E_NOTIMPL; }
IFACEMETHODIMP FaceLockCredential::CommandLinkClicked(DWORD) { return E_NOTIMPL; }

IFACEMETHODIMP FaceLockCredential::GetSerialization(
    CREDENTIAL_PROVIDER_GET_SERIALIZATION_RESPONSE* pcpgsr,
    CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION* pcpcs,
    PWSTR* ppwszOptionalStatusText,
    CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon
) {
    if (!pcpgsr || !pcpcs) return E_INVALIDARG;
    *pcpgsr = CPGSR_NO_CREDENTIAL_NOT_FINISHED;
    ZeroMemory(pcpcs, sizeof(*pcpcs));
    if (ppwszOptionalStatusText) *ppwszOptionalStatusText = nullptr;
    if (pcpsiOptionalStatusIcon) *pcpsiOptionalStatusIcon = CPSI_NONE;

    std::wstring dom, user;
    std::string dpapiB64;
    bool ready = false;
    {
        std::lock_guard<std::mutex> lock(_mutex);
        ready = _verified && !_verifiedDpapiB64.empty();
        if (ready) {
            dom = _verifiedDomain;
            user = _verifiedUser;
            dpapiB64 = _verifiedDpapiB64;
            // One-shot consumption: securely wipe stored DPAPI blob so fresh FaceID is required!
            _verified = false;
            if (!_verifiedDpapiB64.empty()) {
                SecureZeroMemory(_verifiedDpapiB64.data(), _verifiedDpapiB64.size());
                _verifiedDpapiB64.clear();
            }
        }
    }

    if (!ready) {
        // User clicked Submit/Retry button -> immediately wake passive watcher or kick off fresh scan!
        _selected.store(true);
        if (_scanRunning.load()) {
            _manualWakeRequested.store(true);
        } else {
            StartScanThread();
        }
        if (ppwszOptionalStatusText) {
            SHStrDupW(L"Đang quét khuôn mặt FaceLock AI...", ppwszOptionalStatusText);
        }
        return S_OK;
    }

    // Decrypt Windows password inside LogonUI/SYSTEM via DPAPI, pack KERB logon, then wipe RAM!
    std::wstring password;
    HRESULT hr = DecryptVaultPassword(dpapiB64, _userSid, password);
    if (!dpapiB64.empty()) {
        SecureZeroMemory(dpapiB64.data(), dpapiB64.size());
        dpapiB64.clear();
    }
    if (FAILED(hr)) {
        if (ppwszOptionalStatusText) {
            SHStrDupW(L"Không giải mã được kho DPAPI — Hãy mở FaceLock AI để lưu lại mật khẩu.", ppwszOptionalStatusText);
        }
        if (pcpsiOptionalStatusIcon) *pcpsiOptionalStatusIcon = CPSI_ERROR;
        return S_OK;
    }

    ULONG authPkg = 0;
    hr = RetrieveNegotiateAuthPackage(&authPkg);
    if (SUCCEEDED(hr)) {
        KERB_INTERACTIVE_UNLOCK_LOGON kiul{};
        hr = KerbInteractiveUnlockLogonInit(dom.c_str(), user.c_str(), password.c_str(), _cpus, &kiul);
        if (SUCCEEDED(hr)) {
            BYTE* rgb = nullptr;
            DWORD cb = 0;
            hr = KerbInteractiveUnlockLogonPack(kiul, &rgb, &cb);
            if (SUCCEEDED(hr)) {
                pcpcs->ulAuthenticationPackage = authPkg;
                pcpcs->clsidCredentialProvider = CLSID_FaceLockCredentialProvider;
                pcpcs->rgbSerialization = rgb;
                pcpcs->cbSerialization = cb;
                *pcpgsr = CPGSR_RETURN_CREDENTIAL_FINISHED;
            }
        }
        SecureZeroMemory(&kiul, sizeof(kiul));
    }

    // Always wipe decrypted password immediately after packing
    SecureClearString(password);
    return hr;
}

IFACEMETHODIMP FaceLockCredential::ReportResult(
    NTSTATUS ntsStatus,
    NTSTATUS,
    PWSTR* ppwszOptionalStatusText,
    CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon
) {
    if (ppwszOptionalStatusText) *ppwszOptionalStatusText = nullptr;
    if (pcpsiOptionalStatusIcon) *pcpsiOptionalStatusIcon = CPSI_NONE;

    if (ntsStatus != 0) {
        if (ppwszOptionalStatusText) {
            if (IsCloudAccountDomain(_domain)) {
                SHStrDupW(
                    L"Tài khoản Microsoft chưa khớp mật khẩu — Hãy lưu đúng mật khẩu tài khoản Microsoft (không phải mã PIN) trong FaceLock AI.",
                    ppwszOptionalStatusText
                );
            } else {
                SHStrDupW(
                    L"Mật khẩu lưu trong FaceLock không khớp mật khẩu Windows hiện tại — Hãy đăng nhập bằng Password và cập nhật lại.",
                    ppwszOptionalStatusText
                );
            }
        }
        if (pcpsiOptionalStatusIcon) *pcpsiOptionalStatusIcon = CPSI_WARNING;
    }
    return S_OK;
}

bool IsCloudAccountDomain(const std::wstring& dom) {
    return _wcsicmp(dom.c_str(), L"MicrosoftAccount") == 0 ||
           _wcsicmp(dom.c_str(), L"AzureAD") == 0;
}

}  // namespace facelock
