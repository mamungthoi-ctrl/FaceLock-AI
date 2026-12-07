#include "FaceLockProvider.h"
#include "helpers.h"

#include <new>

namespace facelock {

namespace {

// Official Windows Credential Provider field type GUIDs (from Windows SDK Credential Provider V2 spec)
// CPFG_CREDENTIAL_PROVIDER_LOGO  = {2d837775-f6cd-464e-a745-482fd0b47493}
static const GUID kCpfgCredentialProviderLogo = {
    0x2d837775, 0xf6cd, 0x464e, {0xa7, 0x45, 0x48, 0x2f, 0xd0, 0xb4, 0x74, 0x93}
};
// CPFG_CREDENTIAL_PROVIDER_LABEL = {286bbff3-bad4-438f-b007-79b7267c3d48}
static const GUID kCpfgCredentialProviderLabel = {
    0x286bbff3, 0xbad4, 0x438f, {0xb0, 0x07, 0x79, 0xb7, 0x26, 0x7c, 0x3d, 0x48}
};

const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR kFieldDescriptors[FI_NUM_FIELDS] = {
    {FI_TILEIMAGE, CPFT_TILE_IMAGE, const_cast<LPWSTR>(L"FaceLock Icon"), kCpfgCredentialProviderLogo},
    {FI_LABEL, CPFT_LARGE_TEXT, const_cast<LPWSTR>(L"FaceLock AI"), kCpfgCredentialProviderLabel},
    {FI_STATUS, CPFT_SMALL_TEXT, const_cast<LPWSTR>(L"Status"), GUID_NULL},
    {FI_SUBMIT_BUTTON, CPFT_SUBMIT_BUTTON, const_cast<LPWSTR>(L"Quét FaceID"), GUID_NULL},
};

}  // namespace

FaceLockProvider::FaceLockProvider() {
    DllAddRef();
}

FaceLockProvider::~FaceLockProvider() {
    ClearCredentials();
    if (_pProviderEvents) {
        _pProviderEvents->Release();
        _pProviderEvents = nullptr;
    }
    if (_pUserArray) {
        _pUserArray->Release();
        _pUserArray = nullptr;
    }
    DllRelease();
}

void FaceLockProvider::ClearCredentials() {
    for (auto* cred : _credentials) {
        if (cred) {
            cred->ClearOwner();
            cred->CancelActiveScan();
            cred->Release();
        }
    }
    _credentials.clear();
}

void FaceLockProvider::NotifyCredentialsChanged() {
    if (_pProviderEvents) {
        _pProviderEvents->CredentialsChanged(_upAdviseContext);
    }
}

// ---------------------------------------------------------------------------
// IUnknown
// ---------------------------------------------------------------------------
IFACEMETHODIMP_(ULONG) FaceLockProvider::AddRef() {
    return static_cast<ULONG>(++_cRef);
}

IFACEMETHODIMP_(ULONG) FaceLockProvider::Release() {
    LONG c = --_cRef;
    if (c == 0) {
        delete this;
    }
    return static_cast<ULONG>(c);
}

IFACEMETHODIMP FaceLockProvider::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_INVALIDARG;
    *ppv = nullptr;
    if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ICredentialProvider)) {
        *ppv = static_cast<ICredentialProvider*>(this);
        AddRef();
        return S_OK;
    }
    if (IsEqualIID(riid, IID_ICredentialProviderSetUserArray)) {
        *ppv = static_cast<ICredentialProviderSetUserArray*>(this);
        AddRef();
        return S_OK;
    }
    return E_NOINTERFACE;
}

// ---------------------------------------------------------------------------
// ICredentialProviderSetUserArray (Windows 10/11 V2)
// ---------------------------------------------------------------------------
IFACEMETHODIMP FaceLockProvider::SetUserArray(ICredentialProviderUserArray* users) {
    if (_pUserArray) {
        _pUserArray->Release();
        _pUserArray = nullptr;
    }
    if (users) {
        _pUserArray = users;
        _pUserArray->AddRef();
    }
    return S_OK;
}

// ---------------------------------------------------------------------------
// ICredentialProvider
// ---------------------------------------------------------------------------
IFACEMETHODIMP FaceLockProvider::SetUsageScenario(
    CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus,
    DWORD
) {
    // Only appear on Windows Boot Logon and Win+L Unlock (never interfere with UAC or Change Password!)
    switch (cpus) {
        case CPUS_LOGON:
        case CPUS_UNLOCK_WORKSTATION:
            _cpus = cpus;
            return S_OK;
        default:
            return E_NOTIMPL;
    }
}

IFACEMETHODIMP FaceLockProvider::SetSerialization(
    const CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION*
) {
    return E_NOTIMPL;
}

IFACEMETHODIMP FaceLockProvider::Advise(ICredentialProviderEvents* pcpe, UINT_PTR upAdviseContext) {
    if (_pProviderEvents) {
        _pProviderEvents->Release();
        _pProviderEvents = nullptr;
    }
    if (pcpe) {
        _pProviderEvents = pcpe;
        _pProviderEvents->AddRef();
        _upAdviseContext = upAdviseContext;
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::UnAdvise() {
    ClearCredentials();
    if (_pProviderEvents) {
        _pProviderEvents->Release();
        _pProviderEvents = nullptr;
    }
    _upAdviseContext = 0;
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetFieldDescriptorCount(DWORD* pdwCount) {
    if (!pdwCount) return E_INVALIDARG;
    *pdwCount = FI_NUM_FIELDS;
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetFieldDescriptorAt(
    DWORD dwIndex,
    CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR** ppcpfd
) {
    if (!ppcpfd || dwIndex >= FI_NUM_FIELDS) return E_INVALIDARG;
    auto* desc = static_cast<CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR*>(
        CoTaskMemAlloc(sizeof(CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR))
    );
    if (!desc) return E_OUTOFMEMORY;

    HRESULT hr = FieldDescriptorCopy(kFieldDescriptors[dwIndex], desc);
    if (FAILED(hr)) {
        CoTaskMemFree(desc);
        return hr;
    }
    *ppcpfd = desc;
    return S_OK;
}

HRESULT FaceLockProvider::CreateCredentialsForUsers() {
    if (!_credentials.empty()) return S_OK;
    if (!_pUserArray) return S_OK;

    DWORD userCount = 0;
    HRESULT hr = _pUserArray->GetCount(&userCount);
    if (FAILED(hr)) return hr;

    for (DWORD i = 0; i < userCount; ++i) {
        ICredentialProviderUser* pUser = nullptr;
        if (SUCCEEDED(_pUserArray->GetAt(i, &pUser)) && pUser) {
            auto* cred = new (std::nothrow) FaceLockCredential();
            if (cred) {
                if (SUCCEEDED(cred->Initialize(_cpus, kFieldDescriptors, pUser, this))) {
                    _credentials.push_back(cred);
                } else {
                    cred->Release();
                }
            }
            pUser->Release();
        }
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetCredentialCount(
    DWORD* pdwCount,
    DWORD* pdwDefault,
    BOOL* pbAutoLogonWithDefault
) {
    if (!pdwCount || !pdwDefault || !pbAutoLogonWithDefault) return E_INVALIDARG;

    HRESULT hr = CreateCredentialsForUsers();
    if (FAILED(hr)) return hr;

    *pdwCount = static_cast<DWORD>(_credentials.size());
    *pdwDefault = CREDENTIAL_PROVIDER_NO_DEFAULT;
    *pbAutoLogonWithDefault = FALSE;

    // Trigger Auto-Logon ONLY when a credential tile has already passed 128-D + 3D Liveness!
    for (DWORD i = 0; i < _credentials.size(); ++i) {
        if (_credentials[i]->IsVerifiedReady()) {
            *pdwDefault = i;
            *pbAutoLogonWithDefault = TRUE;
            break;
        }
    }
    return S_OK;
}

IFACEMETHODIMP FaceLockProvider::GetCredentialAt(
    DWORD dwIndex,
    ICredentialProviderCredential** ppcpc
) {
    if (!ppcpc || dwIndex >= _credentials.size()) return E_INVALIDARG;
    return _credentials[dwIndex]->QueryInterface(IID_PPV_ARGS(ppcpc));
}

HRESULT FaceLockProvider_CreateInstance(REFIID riid, void** ppv) {
    auto* provider = new (std::nothrow) FaceLockProvider();
    if (!provider) return E_OUTOFMEMORY;
    HRESULT hr = provider->QueryInterface(riid, ppv);
    provider->Release();
    return hr;
}

}  // namespace facelock
