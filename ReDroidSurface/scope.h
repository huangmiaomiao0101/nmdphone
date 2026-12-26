#pragma once
// Bionic provides the Android process name, including the optional :service.
extern "C" const char* getprogname() noexcept;
static bool matchesProcess(const char* package) {
    const char* p=getprogname();
    if (!p) return false;
    while (*package && *p == *package) { ++p; ++package; }
    return !*package && (!*p || *p == ':');
}
