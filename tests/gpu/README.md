# GPU tests

There are no GPU-dependent tests in version 0.1.0. This service performs no
inference and needs no NVIDIA hardware for its default or integration suites.

The directory is reserved by the collection conventions for future tests that
would validate GPU-node attribution fields against real hardware. Any such test
must be marked `@pytest.mark.gpu`, document prerequisites, and must never be
required for basic contribution or CI.
