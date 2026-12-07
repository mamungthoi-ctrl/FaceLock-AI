cmake_minimum_required(VERSION 3.20)
project(FaceLockCredentialProvider LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(NOT WIN32)
    message(FATAL_ERROR "FaceLockCredentialProvider can only be built on Windows.")
endif()

add_library(FaceLockCredentialProvider SHARED
    src/dll.cpp
    src/helpers.cpp
    src/pipe_client.cpp
    src/FaceLockCredential.cpp
    src/FaceLockProvider.cpp
    FaceLockCP.def
)

target_include_directories(FaceLockCredentialProvider PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_compile_definitions(FaceLockCredentialProvider PRIVATE
    UNICODE
    _UNICODE
    WIN32_LEAN_AND_MEAN
    NOMINMAX
)

if(MSVC)
    target_compile_options(FaceLockCredentialProvider PRIVATE /W4 /EHsc /guard:cf /utf-8)
    # Statically link VC++ runtime so LogonUI.exe never fails due to missing vcruntime DLLs!
    set_property(TARGET FaceLockCredentialProvider PROPERTY
        MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>"
    )
endif()

target_link_libraries(FaceLockCredentialProvider PRIVATE
    credui
    secur32
    shlwapi
    crypt32
    bcrypt
    advapi32
    gdi32
    ole32
    oleaut32
    uuid
)
