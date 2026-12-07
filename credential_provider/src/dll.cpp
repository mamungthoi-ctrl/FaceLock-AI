#include <windows.h>
#include <unknwn.h>
#include <atomic>
#include <new>

#include "guid.h"
#include "helpers.h"
#include "FaceLockProvider.h"

namespace {

std::atomic<LONG> g_cDllRef{0};
HINSTANCE g_hInst = nullptr;

class FaceLockClassFactory : public IClassFactory {
public:
    FaceLockClassFactory() { facelock::DllAddRef(); }

    IFACEMETHODIMP_(ULONG) AddRef() override {
        return static_cast<ULONG>(++_cRef);
    }

    IFACEMETHODIMP_(ULONG) Release() override {
        LONG c = --_cRef;
        if (c == 0) {
            delete this;
        }
        return static_cast<ULONG>(c);
    }

    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IClassFactory)) {
            *ppv = static_cast<IClassFactory*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }

    IFACEMETHODIMP CreateInstance(IUnknown* pUnkOuter, REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (pUnkOuter != nullptr) {
            return CLASS_E_NOAGGREGATION;
        }
        return facelock::FaceLockProvider_CreateInstance(riid, ppv);
    }

    IFACEMETHODIMP LockServer(BOOL fLock) override {
        if (fLock) {
            facelock::DllAddRef();
        } else {
            facelock::DllRelease();
        }
        return S_OK;
    }

private:
    virtual ~FaceLockClassFactory() { facelock::DllRelease(); }
    std::atomic<LONG> _cRef{1};
};

}  // namespace

namespace facelock {

void DllAddRef() {
    ++g_cDllRef;
}

void DllRelease() {
    --g_cDllRef;
}

}  // namespace facelock

STDAPI DllCanUnloadNow() {
    return (g_cDllRef.load() > 0) ? S_FALSE : S_OK;
}

STDAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, void** ppv) {
    if (!ppv) return E_INVALIDARG;
    *ppv = nullptr;
    if (!IsEqualCLSID(rclsid, CLSID_FaceLockCredentialProvider)) {
        return CLASS_E_CLASSNOTAVAILABLE;
    }
    auto* factory = new (std::nothrow) FaceLockClassFactory();
    if (!factory) return E_OUTOFMEMORY;
    HRESULT hr = factory->QueryInterface(riid, ppv);
    factory->Release();
    return hr;
}

BOOL WINAPI DllMain(HINSTANCE hinstDll, DWORD dwReason, LPVOID) {
    if (dwReason == DLL_PROCESS_ATTACH) {
        g_hInst = hinstDll;
        DisableThreadLibraryCalls(hinstDll);
    }
    return TRUE;
}
