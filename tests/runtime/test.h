#ifndef RUNTIME_TEST_H
#define RUNTIME_TEST_H
#ifdef NDEBUG
#error Tests require enabled assertions
#endif
#include <assert.h>
#include <stdio.h>

#define RUN(test) do { test(); puts("ok " #test); } while (0)
#endif
