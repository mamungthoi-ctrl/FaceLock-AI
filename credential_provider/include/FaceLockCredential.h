#pragma once

#include <windows.h>
#include <credentialprovider.h>
#include <atomic>
#include <mutex>
#include <string>
#include <thread>

namespace facelock {

enum FACELOCK_FIELD_ID {
    FI_TILEIMAGE = 0,
    FI_LABEL = 1,
    FI_STATUS = 2,
    FI_SUBMIT_BUTTON = 3,
    FI_NUM_FIELDS = 4
};

class FaceLockProvider;

class FaceLockCredential : public ICredentialProviderCredential2 {
public:
    FaceLockCredential();

    HRESULT Initialize(
        CREDENTIAL_PROVIDER_USAGE_SCENARIO cpus,
        const CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR* rgcpfd,
        ICredentialProviderUser* pUser,
        FaceLockProvider* pOwnerProvider
    );

    void CancelActiveScan();
    void ClearOwner();
    bool IsVerifiedReady() const;

    // IUnknown
    IFACEMETHODIMP_(ULONG) AddRef() override;
    IFACEMETHODIMP_(ULONG) Release() override;
    IFACEMETHODIMP QueryInterface(REFIID riid, void** ppv) override;

    // ICredentialProviderCredential
    IFACEMETHODIMP Advise(ICredentialProviderCredentialEvents* pcpce) override;
    IFACEMETHODIMP UnAdvise() override;
    IFACEMETHODIMP SetSelected(BOOL* pbAutoLogon) override;
    IFACEMETHODIMP SetDeselected() override;
    IFACEMETHODIMP GetFieldState(
        DWORD dwFieldID,
        CREDENTIAL_PROVIDER_FIELD_STATE* pcpfs,
        CREDENTIAL_PROVIDER_FIELD_INTERACTIVE_STATE* pcpfis
    ) override;
    IFACEMETHODIMP GetStringValue(DWORD dwFieldID, PWSTR* ppwsz) override;
    IFACEMETHODIMP GetBitmapValue(DWORD dwFieldID, HBITMAP* phbmp) override;
    IFACEMETHODIMP GetCheckboxValue(DWORD dwFieldID, BOOL* pbChecked, PWSTR* ppwszLabel) override;
    IFACEMETHODIMP GetComboBoxValueCount(DWORD dwFieldID, DWORD* pcItems, DWORD* pdwSelectedItem) override;
    IFACEMETHODIMP GetComboBoxValueAt(DWORD dwFieldID, DWORD dwItem, PWSTR* ppwszItem) override;
    IFACEMETHODIMP GetSubmitButtonValue(DWORD dwFieldID, DWORD* pdwAdjacentTo) override;
    IFACEMETHODIMP SetStringValue(DWORD dwFieldID, PCWSTR pwz) override;
    IFACEMETHODIMP SetCheckboxValue(DWORD dwFieldID, BOOL bChecked) override;
    IFACEMETHODIMP SetComboBoxSelectedValue(DWORD dwFieldID, DWORD dwSelectedItem) override;
    IFACEMETHODIMP CommandLinkClicked(DWORD dwFieldID) override;
    IFACEMETHODIMP GetSerialization(
        CREDENTIAL_PROVIDER_GET_SERIALIZATION_RESPONSE* pcpgsr,
        CREDENTIAL_PROVIDER_CREDENTIAL_SERIALIZATION* pcpcs,
        PWSTR* ppwszOptionalStatusText,
        CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon
    ) override;
    IFACEMETHODIMP ReportResult(
        NTSTATUS ntsStatus,
        NTSTATUS ntsSubstatus,
        PWSTR* ppwszOptionalStatusText,
        CREDENTIAL_PROVIDER_STATUS_ICON* pcpsiOptionalStatusIcon
    ) override;

    // ICredentialProviderCredential2
    IFACEMETHODIMP GetUserSid(PWSTR* sid) override;

private:
    virtual ~FaceLockCredential();

    void StartScanThread();
    void StopScanThread();
    void UpdateStatusText(const std::wstring& text);

    std::atomic<LONG> _cRef{1};
    CREDENTIAL_PROVIDER_USAGE_SCENARIO _cpus = CPUS_INVALID;
    CREDENTIAL_PROVIDER_FIELD_DESCRIPTOR _rgFieldDescriptors[FI_NUM_FIELDS]{};

    std::wstring _userSid;
    std::wstring _username;
    std::wstring _domain;
    std::wstring _statusText = L"Sẵn sàng quét khuôn mặt FaceLock AI";

    mutable std::mutex _mutex;
    bool _verified = false;
    std::wstring _verifiedDomain;
    std::wstring _verifiedUser;
    std::string _verifiedDpapiB64;

    ICredentialProviderCredentialEvents* _pEvents = nullptr;
    FaceLockProvider* _pOwnerProvider = nullptr;  // non-owning back-pointer cleared on release

    std::atomic<bool> _selected{false};
    std::atomic<bool> _manualWakeRequested{false};
    std::atomic<bool> _scanCancelled{false};
    std::atomic<bool> _scanRunning{false};
    std::thread _scanThread;
};

}  // namespace facelock
