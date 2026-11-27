// Record output and command input over USB-Serial-JTAG, per docs/protocol.md.
#include "proto.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_app_desc.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define MAX_CMDS 16
#define MAX_COUNTERS 8
#define MAX_ARGS 16

static const char *s_rx_id = "unknown";
static SemaphoreHandle_t s_tx_lock;
static volatile uint32_t s_odrop, s_lines, s_cmds, s_nohost, s_rst;
static volatile bool s_host;
static int64_t s_stall_since;

static struct { const char *name; proto_cmd_fn fn; } s_cmds_tab[MAX_CMDS];
static int s_ncmds;
static struct { const char *key; volatile uint32_t *val; } s_ctr[MAX_COUNTERS];
static int s_nctr;

// ---------------------------------------------------------------- line building

static void rec_putc(rec_t *r, char c)
{
    if (r->len + 2 < REC_MAX) {          // keep room for '\n' and NUL
        r->buf[r->len++] = c;
    } else {
        r->overflow = true;
    }
}

static void rec_puts(rec_t *r, const char *s)
{
    while (*s) {
        rec_putc(r, *s++);
    }
}

void rec_begin_at(rec_t *r, const char *type, int64_t t_us)
{
    r->len = 0;
    r->overflow = false;
    rec_puts(r, type);
    rec_u64(r, (uint64_t)t_us);
}

void rec_begin(rec_t *r, const char *type)
{
    rec_begin_at(r, type, esp_timer_get_time());
}

void rec_u64(rec_t *r, uint64_t v)
{
    char tmp[24];
    snprintf(tmp, sizeof tmp, ",%" PRIu64, v);
    rec_puts(r, tmp);
}

void rec_u32(rec_t *r, uint32_t v)
{
    char tmp[16];
    snprintf(tmp, sizeof tmp, ",%" PRIu32, v);
    rec_puts(r, tmp);
}

void rec_i32(rec_t *r, int32_t v)
{
    char tmp[16];
    snprintf(tmp, sizeof tmp, ",%" PRId32, v);
    rec_puts(r, tmp);
}

void rec_str(rec_t *r, const char *s)
{
    rec_putc(r, ',');
    rec_puts(r, s);
}

void rec_empty(rec_t *r)
{
    rec_putc(r, ',');
}

static const char HEX[] = "0123456789abcdef";

void rec_hex(rec_t *r, const uint8_t *data, size_t n)
{
    rec_putc(r, ',');
    for (size_t i = 0; i < n; i++) {
        rec_putc(r, HEX[data[i] >> 4]);
        rec_putc(r, HEX[data[i] & 15]);
    }
}

void rec_hex16(rec_t *r, uint16_t v)
{
    rec_putc(r, ',');
    for (int s = 12; s >= 0; s -= 4) {
        rec_putc(r, HEX[(v >> s) & 15]);
    }
}

void rec_mac(rec_t *r, const uint8_t mac[6])
{
    rec_putc(r, ',');
    for (int i = 0; i < 6; i++) {
        if (i) {
            rec_putc(r, ':');
        }
        rec_putc(r, HEX[mac[i] >> 4]);
        rec_putc(r, HEX[mac[i] & 15]);
    }
}

bool rec_end(rec_t *r)
{
    if (r->overflow) {
        s_odrop++;
        return false;
    }
    r->buf[r->len++] = '\n';
    // Host speaks first: USB-Serial-JTAG output written while no host is reading the port can wedge
    // the TX path, so stay silent until the host sends a line, and go silent again if output stalls.
    if (!s_host) {
        s_nohost++;
        return false;
    }
    bool ok = false;
    if (xSemaphoreTake(s_tx_lock, pdMS_TO_TICKS(20)) == pdTRUE) {
        int n = usb_serial_jtag_write_bytes(r->buf, r->len, pdMS_TO_TICKS(5));
        xSemaphoreGive(s_tx_lock);
        ok = (n == (int)r->len);
    }
    if (ok) {
        s_lines++;
        s_stall_since = 0;
    } else {
        s_odrop++;
        int64_t now = esp_timer_get_time();
        if (s_stall_since == 0) {
            s_stall_since = now;
        } else if (now - s_stall_since > 500000) {
            s_host = false;              // nobody has read for 0.5 s: wait for the host to speak again
            s_stall_since = 0;
        }
    }
    return ok;
}

// ---------------------------------------------------------------- built-in records

static void send_hello(void)
{
    uint8_t mac[6] = {0};
    esp_read_mac(mac, ESP_MAC_BASE);
    rec_t r;
    rec_begin(&r, "H");
    rec_str(&r, s_rx_id);
    rec_str(&r, CONFIG_IDF_TARGET);
    rec_str(&r, esp_app_get_description()->version);
    rec_mac(&r, mac);
    rec_end(&r);
}

static void send_counters(void)
{
    rec_t r;
    char tmp[40];
    rec_begin(&r, "N");
    snprintf(tmp, sizeof tmp, "lines=%" PRIu32, s_lines);
    rec_str(&r, tmp);
    snprintf(tmp, sizeof tmp, "odrop=%" PRIu32, s_odrop);
    rec_str(&r, tmp);
    snprintf(tmp, sizeof tmp, "cmds=%" PRIu32, s_cmds);
    rec_str(&r, tmp);
    snprintf(tmp, sizeof tmp, "heap=%" PRIu32, (uint32_t)esp_get_free_heap_size());
    rec_str(&r, tmp);
    snprintf(tmp, sizeof tmp, "nohost=%" PRIu32, s_nohost);
    rec_str(&r, tmp);
    snprintf(tmp, sizeof tmp, "rst=%" PRIu32, s_rst);
    rec_str(&r, tmp);
    for (int i = 0; i < s_nctr; i++) {
        snprintf(tmp, sizeof tmp, "%s=%" PRIu32, s_ctr[i].key, *s_ctr[i].val);
        rec_str(&r, tmp);
    }
    rec_end(&r);
}

void proto_ack(int argc, char **argv)
{
    rec_t r;
    rec_begin(&r, "ACK");
    for (int i = 0; i < argc; i++) {
        rec_str(&r, argv[i]);
    }
    rec_end(&r);
}

void proto_err(const char *cmd, const char *reason)
{
    rec_t r;
    rec_begin(&r, "ERR");
    rec_str(&r, cmd);
    rec_str(&r, reason);
    rec_end(&r);
}

static void cmd_ping(int argc, char **argv) { proto_ack(argc, argv); }
static void cmd_ver(int argc, char **argv) { (void)argc; (void)argv; send_hello(); }
static void cmd_stat(int argc, char **argv) { (void)argc; (void)argv; send_counters(); }

void proto_register_cmd(const char *name, proto_cmd_fn fn)
{
    if (s_ncmds < MAX_CMDS) {
        s_cmds_tab[s_ncmds].name = name;
        s_cmds_tab[s_ncmds].fn = fn;
        s_ncmds++;
    }
}

void proto_register_counter(const char *key, volatile uint32_t *value)
{
    if (s_nctr < MAX_COUNTERS) {
        s_ctr[s_nctr].key = key;
        s_ctr[s_nctr].val = value;
        s_nctr++;
    }
}

// ---------------------------------------------------------------- tasks

static void dispatch(char *line)
{
    char *argv[MAX_ARGS];
    int argc = 0;
    for (char *p = line; argc < MAX_ARGS;) {
        argv[argc++] = p;
        char *comma = strchr(p, ',');
        if (!comma) {
            break;
        }
        *comma = '\0';
        p = comma + 1;
    }
    if (argc == 0 || argv[0][0] == '\0') {
        return;
    }
    for (int i = 0; i < s_ncmds; i++) {
        if (strcmp(argv[0], s_cmds_tab[i].name) == 0) {
            s_cmds++;
            s_cmds_tab[i].fn(argc, argv);
            return;
        }
    }
    proto_err(argv[0], "unknown");
}

static void rx_task(void *arg)
{
    char line[128];
    size_t len = 0;
    uint8_t buf[64];
    for (;;) {
        int n = usb_serial_jtag_read_bytes(buf, sizeof buf, portMAX_DELAY);
        if (n > 0 && !s_host) {
            s_host = true;               // the host is reading again
            s_stall_since = 0;
            send_hello();
        }
        for (int i = 0; i < n; i++) {
            char c = (char)buf[i];
            if (c == '\n' || c == '\r') {
                if (len) {
                    line[len] = '\0';
                    dispatch(line);
                    len = 0;
                }
            } else if (len + 1 < sizeof line) {
                line[len++] = c;
            } else {
                len = 0;                 // overlong line: discard
            }
        }
    }
}

static void beat_task(void *arg)
{
    TickType_t last = xTaskGetTickCount();
    uint32_t k = 0;
    for (;;) {
        vTaskDelayUntil(&last, pdMS_TO_TICKS(100));
        rec_t r;
        rec_begin(&r, "T");
        rec_end(&r);
        k++;
        if (k % 50 == 0) {
            send_counters();
        }
        if (k % 100 == 0) {
            send_hello();
        }
    }
}

void proto_init(const char *rx_id)
{
    s_rx_id = rx_id;
    s_rst = (uint32_t)esp_reset_reason();
    s_tx_lock = xSemaphoreCreateMutex();

    usb_serial_jtag_driver_config_t cfg = USB_SERIAL_JTAG_DRIVER_CONFIG_DEFAULT();
    cfg.tx_buffer_size = 16384;
    cfg.rx_buffer_size = 1024;
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&cfg));
    // Route ESP-IDF logs through the same driver so they never collide with records mid-line.
    usb_serial_jtag_vfs_use_driver();
    esp_log_level_set("*", ESP_LOG_WARN);

    proto_register_cmd("PING", cmd_ping);
    proto_register_cmd("VER", cmd_ver);
    proto_register_cmd("STAT", cmd_stat);

    xTaskCreate(rx_task, "proto_rx", 4096, NULL, 5, NULL);
    xTaskCreate(beat_task, "proto_beat", 3072, NULL, 4, NULL);
    send_hello();
}
