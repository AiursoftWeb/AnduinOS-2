/*
 * Minimal freestanding UEFI TPM 2.0 PCR oracle ("fake Windows Boot Manager").
 *
 * Deployed at \EFI\Microsoft\Boot\bootmgfw.efi on a disposable acceptance-test
 * ESP and signed with a disposable test certificate enrolled into the test
 * VM's Secure Boot db.  When booted, it reads live SecureBoot state plus
 * SHA-256 PCR 4 and PCR 7 directly from the VM's TPM 2.0 (swtpm) via
 * EFI_TCG2_PROTOCOL, prints deterministic marker lines to the UEFI console
 * (mirrored to serial0), and shuts the VM down cleanly.
 */

#include <stddef.h>
#include <stdint.h>

typedef uint64_t UINTN;
typedef uint64_t EFI_STATUS;
typedef void *EFI_HANDLE;
typedef uint16_t CHAR16;

#define EFI_SUCCESS ((EFI_STATUS)0)
#define EFI_RESET_SHUTDOWN 2

typedef struct {
    uint32_t Data1;
    uint16_t Data2;
    uint16_t Data3;
    uint8_t Data4[8];
} EFI_GUID;

typedef struct {
    uint64_t Signature;
    uint32_t Revision;
    uint32_t HeaderSize;
    uint32_t CRC32;
    uint32_t Reserved;
} EFI_TABLE_HEADER;

typedef struct EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL;
struct EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL {
    void *Reset;
    EFI_STATUS (*OutputString)(EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, const CHAR16 *String);
};

typedef struct {
    EFI_TABLE_HEADER Hdr;
    void *GetTime;
    void *SetTime;
    void *GetWakeupTime;
    void *SetWakeupTime;
    void *SetVirtualAddressMap;
    void *ConvertPointer;
    EFI_STATUS (*GetVariable)(
        const CHAR16 *VariableName,
        const EFI_GUID *VendorGuid,
        uint32_t *Attributes,
        UINTN *DataSize,
        void *Data
    );
    void *GetNextVariableName;
    void *SetVariable;
    void *GetNextHighMonotonicCount;
    void (*ResetSystem)(
        int ResetType,
        EFI_STATUS ResetStatus,
        UINTN DataSize,
        void *ResetData
    );
} EFI_RUNTIME_SERVICES;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    void *Pad0[28];
    EFI_STATUS (*Stall)(UINTN Microseconds);
    void *Pad1[8];
    EFI_STATUS (*LocateProtocol)(
        const EFI_GUID *Protocol,
        void *Registration,
        void **Interface
    );
} EFI_BOOT_SERVICES;

typedef struct {
    EFI_TABLE_HEADER Hdr;
    CHAR16 *FirmwareVendor;
    uint32_t FirmwareRevision;
    EFI_HANDLE ConsoleInHandle;
    void *ConIn;
    EFI_HANDLE ConsoleOutHandle;
    EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *ConOut;
    EFI_HANDLE StandardErrorHandle;
    EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *StdErr;
    EFI_RUNTIME_SERVICES *RuntimeServices;
    EFI_BOOT_SERVICES *BootServices;
} EFI_SYSTEM_TABLE;

typedef struct EFI_TCG2_PROTOCOL EFI_TCG2_PROTOCOL;
struct EFI_TCG2_PROTOCOL {
    void *GetCapability;
    void *GetEventLog;
    void *HashLogExtendEvent;
    EFI_STATUS (*SubmitCommand)(
        EFI_TCG2_PROTOCOL *This,
        uint32_t InputParameterBlockSize,
        uint8_t *InputParameterBlock,
        uint32_t OutputParameterBlockSize,
        uint8_t *OutputParameterBlock
    );
};

static const EFI_GUID kGlobalVariableGuid = {
    0x8BE4DF61u, 0x93CAu, 0x11D2u,
    { 0xAAu, 0x0Du, 0x00u, 0xE0u, 0x98u, 0x03u, 0x2Bu, 0x8Cu }
};

static const EFI_GUID kTcg2ProtocolGuid = {
    0x607F766Cu, 0x7455u, 0x42BEu,
    { 0x93u, 0x0Bu, 0xE4u, 0xD7u, 0x6Du, 0xB2u, 0x72u, 0x0Fu }
};

static void print_ascii(EFI_SYSTEM_TABLE *st, const char *text) {
    CHAR16 buf[96];
    size_t pos = 0;
    if (!st || !st->ConOut || !st->ConOut->OutputString) {
        return;
    }
    while (*text) {
        if (pos + 2 >= sizeof(buf) / sizeof(buf[0])) {
            buf[pos] = 0;
            st->ConOut->OutputString(st->ConOut, buf);
            pos = 0;
        }
        if (*text == '\n') {
            buf[pos++] = '\r';
        }
        buf[pos++] = (CHAR16)(unsigned char)(*text++);
    }
    if (pos > 0) {
        buf[pos] = 0;
        st->ConOut->OutputString(st->ConOut, buf);
    }
}

static void print_hex(EFI_SYSTEM_TABLE *st, const uint8_t *bytes, size_t len) {
    static const char kHex[] = "0123456789abcdef";
    char out[65];
    size_t pos = 0;
    for (size_t i = 0; i < len; i++) {
        out[pos++] = kHex[(bytes[i] >> 4) & 0x0Fu];
        out[pos++] = kHex[bytes[i] & 0x0Fu];
        if (pos == 64) {
            out[pos] = '\0';
            print_ascii(st, out);
            pos = 0;
        }
    }
    if (pos > 0) {
        out[pos] = '\0';
        print_ascii(st, out);
    }
}

static uint32_t read_be32(const uint8_t *p) {
    return ((uint32_t)p[0] << 24)
        | ((uint32_t)p[1] << 16)
        | ((uint32_t)p[2] << 8)
        | (uint32_t)p[3];
}

static uint16_t read_be16(const uint8_t *p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static int read_pcr_sha256(EFI_TCG2_PROTOCOL *tcg2, uint8_t pcr_index, uint8_t digest[32]) {
    uint8_t cmd[20];
    uint8_t resp[128];

    /* TPM_ST_NO_SESSIONS (0x8001), size=20, TPM_CC_PCR_Read (0x0000017E) */
    cmd[0] = 0x80; cmd[1] = 0x01;
    cmd[2] = 0x00; cmd[3] = 0x00; cmd[4] = 0x00; cmd[5] = 0x14;
    cmd[6] = 0x00; cmd[7] = 0x00; cmd[8] = 0x01; cmd[9] = 0x7E;
    /* TPML_PCR_SELECTION: count=1, hash=TPM_ALG_SHA256 (0x000B), sizeofSelect=3 */
    cmd[10] = 0x00; cmd[11] = 0x00; cmd[12] = 0x00; cmd[13] = 0x01;
    cmd[14] = 0x00; cmd[15] = 0x0B;
    cmd[16] = 0x03;
    cmd[17] = 0x00; cmd[18] = 0x00; cmd[19] = 0x00;
    if (pcr_index >= 24) {
        return -1;
    }
    cmd[17 + (pcr_index / 8)] = (uint8_t)(1u << (pcr_index % 8));

    for (size_t i = 0; i < sizeof(resp); i++) {
        resp[i] = 0;
    }

    EFI_STATUS st = tcg2->SubmitCommand(tcg2, (uint32_t)sizeof(cmd), cmd, (uint32_t)sizeof(resp), resp);
    if (st != EFI_SUCCESS) {
        return -2;
    }

    uint32_t resp_size = read_be32(resp + 2);
    uint32_t resp_code = read_be32(resp + 6);
    if (resp_code != 0 || resp_size < 30 || resp_size > sizeof(resp)) {
        return -3;
    }

    uint32_t sel_count = read_be32(resp + 14);
    if (sel_count != 1) {
        return -4;
    }
    uint8_t sel_size = resp[20];
    size_t offset = (size_t)21 + (size_t)sel_size;
    if (offset + 6 > resp_size) {
        return -5;
    }
    uint32_t digest_count = read_be32(resp + offset);
    uint16_t digest_size = read_be16(resp + offset + 4);
    offset += 6;
    if (digest_count != 1 || digest_size != 32 || offset + 32 > resp_size) {
        return -6;
    }
    for (size_t i = 0; i < 32; i++) {
        digest[i] = resp[offset + i];
    }
    return 0;
}

EFI_STATUS efi_main(EFI_HANDLE image_handle, EFI_SYSTEM_TABLE *st) {
    (void)image_handle;
    static const CHAR16 kSecureBootVar[] = {
        'S','e','c','u','r','e','B','o','o','t',0
    };

    print_ascii(st, "\nFAKE_WIN_ORACLE_START\n");

    uint8_t sb_val = 0;
    UINTN sb_size = sizeof(sb_val);
    uint32_t attrs = 0;
    EFI_STATUS sb_status = st->RuntimeServices->GetVariable(
        kSecureBootVar, &kGlobalVariableGuid, &attrs, &sb_size, &sb_val
    );
    if (sb_status == EFI_SUCCESS && sb_size == 1 && sb_val == 1) {
        print_ascii(st, "FAKE_WIN_ORACLE_SB=1\n");
    } else {
        print_ascii(st, "FAKE_WIN_ORACLE_SB=0\n");
    }

    EFI_TCG2_PROTOCOL *tcg2 = NULL;
    EFI_STATUS tcg_status = st->BootServices->LocateProtocol(&kTcg2ProtocolGuid, NULL, (void **)&tcg2);
    if (tcg_status != EFI_SUCCESS || !tcg2) {
        print_ascii(st, "FAKE_WIN_ORACLE_ERROR=NO_TCG2\n");
    } else {
        uint8_t pcr4[32];
        uint8_t pcr7[32];
        if (read_pcr_sha256(tcg2, 4, pcr4) == 0) {
            print_ascii(st, "FAKE_WIN_ORACLE_PCR4=");
            print_hex(st, pcr4, 32);
            print_ascii(st, "\n");
        } else {
            print_ascii(st, "FAKE_WIN_ORACLE_ERROR=PCR4_READ_FAILED\n");
        }
        if (read_pcr_sha256(tcg2, 7, pcr7) == 0) {
            print_ascii(st, "FAKE_WIN_ORACLE_PCR7=");
            print_hex(st, pcr7, 32);
            print_ascii(st, "\n");
        } else {
            print_ascii(st, "FAKE_WIN_ORACLE_ERROR=PCR7_READ_FAILED\n");
        }
    }

    print_ascii(st, "FAKE_WIN_ORACLE_DONE\n");
    if (st->BootServices && st->BootServices->Stall) {
        st->BootServices->Stall(500000);
    }
    st->RuntimeServices->ResetSystem(EFI_RESET_SHUTDOWN, EFI_SUCCESS, 0, NULL);
    return EFI_SUCCESS;
}
