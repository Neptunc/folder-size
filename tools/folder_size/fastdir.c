/* Enumerate only the requested directory. No raw-volume access or elevation. */
#define PY_SSIZE_T_CLEAN
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
/* Both ABI variants can share a Windows include directory. Build for the GIL ABI only. */
#include <pyconfig.h>
#undef Py_GIL_DISABLED
#include <Python.h>
#include <stddef.h>
#include <windows.h>

static PyObject *read_dir(PyObject *module, PyObject *args) {
    PyObject *path, *prefix, *item_type, *files, *dirs, *skips, *stop;
    if (!PyArg_ParseTuple(args, "UUOO!O!O!O", &path, &prefix, &item_type,
                          &PyList_Type, &files, &PyList_Type, &dirs, &PyList_Type, &skips, &stop))
        return NULL;
    wchar_t *name = PyUnicode_AsWideCharString(path, NULL);
    if (!name) return NULL;
    HANDLE dir;
    DWORD error = 0;
    Py_BEGIN_ALLOW_THREADS
    dir = CreateFileW(name, FILE_LIST_DIRECTORY,
                      FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                      OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, NULL);
    if (dir == INVALID_HANDLE_VALUE) error = GetLastError();
    Py_END_ALLOW_THREADS
    PyMem_Free(name);
    if (error) return PyErr_SetExcFromWindowsErrWithFilenameObject(PyExc_OSError, error, path);

    /* FILE_FULL_DIR_INFO records are 8-byte aligned. */
    ULONGLONG buffer[8192];
    PyObject *result = NULL;
    for (;;) {
        if (stop != Py_None) {
            PyObject *cancelled = PyObject_CallNoArgs(stop);
            if (!cancelled) break;
            int cancel = PyObject_IsTrue(cancelled);
            Py_DECREF(cancelled);
            if (cancel < 0) break;
            if (cancel) { result = Py_NewRef(Py_False); break; }
        }
        Py_BEGIN_ALLOW_THREADS
        if (!GetFileInformationByHandleEx(dir, FileFullDirectoryInfo, buffer, sizeof(buffer)))
            error = GetLastError();
        Py_END_ALLOW_THREADS
        if (error) {
            if (error == ERROR_NO_MORE_FILES) result = Py_NewRef(Py_True);
            else PyErr_SetExcFromWindowsErrWithFilenameObject(PyExc_OSError, error, path);
            break;
        }
        size_t offset = 0;
        for (;;) {
            const size_t remaining = sizeof(buffer) - offset;
            const size_t header = offsetof(FILE_FULL_DIR_INFO, FileName);
            if (remaining < header) goto invalid;
            FILE_FULL_DIR_INFO *entry = (FILE_FULL_DIR_INFO *)((BYTE *)buffer + offset);
            DWORD next = entry->NextEntryOffset, bytes = entry->FileNameLength;
            if (!bytes || bytes % sizeof(WCHAR) || bytes > remaining - header ||
                (next && (next < header + bytes || next >= remaining || next % 8))) goto invalid;
            const WCHAR *s = entry->FileName;
            size_t n = bytes / sizeof(WCHAR);
            if (!(s[0] == L'.' && (n == 1 || (n == 2 && s[1] == L'.')))) {
                PyObject *leaf = PyUnicode_FromWideChar(s, n);
                if (!leaf) goto done;
                PyObject *value = PyUnicode_Concat(prefix, leaf);
                Py_DECREF(leaf);
                if (!value) goto done;
                PyObject *dest;
                if (entry->FileAttributes & (FILE_ATTRIBUTE_REPARSE_POINT | FILE_ATTRIBUTE_DEVICE)) {
                    dest = skips;
                } else if (entry->FileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
                    dest = dirs;
                } else {
                    PyObject *size = PyLong_FromLongLong(entry->EndOfFile.QuadPart);
                    PyObject *item = size ? PyObject_CallFunctionObjArgs(item_type, size, value, NULL) : NULL;
                    Py_XDECREF(size);
                    Py_DECREF(value);
                    if (!item) goto done;
                    value = item;
                    dest = files;
                }
                int failed = PyList_Append(dest, value);
                Py_DECREF(value);
                if (failed) goto done;
            }
            if (!next) break;
            offset += next;
        }
    }
    goto done;
invalid:
    PyErr_SetString(PyExc_OSError, "Invalid Windows directory record");
done:
    CloseHandle(dir);
    return result;
}

static PyMethodDef methods[] = {
    {"read_dir", read_dir, METH_VARARGS, "Read one directory into three lists."},
    {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_fastdir", NULL, -1, methods};
PyMODINIT_FUNC PyInit__fastdir(void) {return PyModule_Create(&module);}
