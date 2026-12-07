#pragma once

#include <guiddef.h>

// Unique CLSID for FaceLock AI Windows Credential Provider V2
// {7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}
static const GUID CLSID_FaceLockCredentialProvider = {
    0x7a4d8f21,
    0x9b63,
    0x4c5e,
    {0xa2, 0x81, 0x5f, 0x3c, 0x1e, 0x8d, 0x42, 0x09}
};

static constexpr const wchar_t* FACELOCK_CLSID_STRING =
    L"{7A4D8F21-9B63-4C5E-A281-5F3C1E8D4209}";

static constexpr const wchar_t* FACELOCK_PIPE_NAME =
    L"\\\\.\\pipe\\FaceLockAuthPipe";

static constexpr const char* FACELOCK_ENTROPY_PREFIX =
    "FaceLockAI::WinLogonVault::v1::";
