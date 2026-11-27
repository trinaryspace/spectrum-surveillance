// Record output and command input over USB-Serial-JTAG, per docs/protocol.md.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define REC_MAX 256

typedef struct {
    char buf[REC_MAX];
    size_t len;
    bool overflow;
} rec_t;

// Starts the USB driver, the 100 ms `T` heartbeat, the 10 s `H` hello, the 5 s `N` counters
// and the command reader. `rx_id` must stay valid for the program's lifetime.
void proto_init(const char *rx_id);

// Build one line: rec_begin() writes "<type>,<t_us>", each rec_* appends ",<field>",
// rec_end() appends '\n' and sends the whole line in one write (lines are never interleaved).
void rec_begin(rec_t *r, const char *type);
void rec_begin_at(rec_t *r, const char *type, int64_t t_us);
void rec_u32(rec_t *r, uint32_t v);
void rec_i32(rec_t *r, int32_t v);
void rec_u64(rec_t *r, uint64_t v);
void rec_str(rec_t *r, const char *s);                    // caller guarantees no ',' or '\n'
void rec_hex(rec_t *r, const uint8_t *data, size_t n);    // lowercase hex, for free text
void rec_hex16(rec_t *r, uint16_t v);                     // 4 hex digits
void rec_mac(rec_t *r, const uint8_t mac[6]);             // aa:bb:cc:dd:ee:ff, mac[0] first
void rec_empty(rec_t *r);                                  // an empty field
bool rec_end(rec_t *r);                                    // false if the line was dropped

// Commands: the reader splits "NAME,a,b" into argv and calls the handler registered for NAME.
// PING, VER and STAT are built in.
typedef void (*proto_cmd_fn)(int argc, char **argv);
void proto_register_cmd(const char *name, proto_cmd_fn fn);
void proto_ack(int argc, char **argv);                     // ACK,<t_us>,<argv...>
void proto_err(const char *cmd, const char *reason);       // ERR,<t_us>,<cmd>,<reason>

// Extra counters printed in every `N` record as key=value. Up to 8.
void proto_register_counter(const char *key, volatile uint32_t *value);

#ifdef __cplusplus
}
#endif
