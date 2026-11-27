// R2: passive BLE advertising receiver for the XIAO ESP32-C5 (802.15.4 mode to follow).
// Passive scan only: the radio never sends scan requests. Emits B records (docs/protocol.md).
#include <string.h>

#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "host/ble_gap.h"
#include "host/ble_hs.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "nvs_flash.h"
#include "proto.h"

static volatile uint32_t s_adv, s_restart;

typedef struct {
    bool have_company;
    uint16_t company;
    bool have_svc;
    uint16_t svc16;
    uint8_t name_len;
    const uint8_t *name;
} adv_info_t;

static void parse_ad(const uint8_t *d, int len, adv_info_t *out)
{
    memset(out, 0, sizeof *out);
    for (int i = 0; i + 1 < len;) {
        uint8_t flen = d[i];
        if (flen == 0 || i + 1 + flen > len) {
            return;
        }
        uint8_t type = d[i + 1];
        const uint8_t *v = d + i + 2;
        int vlen = flen - 1;
        switch (type) {
        case 0xFF:                      // manufacturer specific data
            if (!out->have_company && vlen >= 2) {
                out->company = v[0] | (v[1] << 8);
                out->have_company = true;
            }
            break;
        case 0x02:                      // incomplete / complete list of 16-bit UUIDs
        case 0x03:
        case 0x16:                      // service data, 16-bit UUID
            if (!out->have_svc && vlen >= 2) {
                out->svc16 = v[0] | (v[1] << 8);
                out->have_svc = true;
            }
            break;
        case 0x08:                      // shortened local name
        case 0x09:                      // complete local name
            if (type == 0x09 || out->name_len == 0) {
                out->name = v;
                out->name_len = vlen > 64 ? 64 : vlen;
            }
            break;
        default:
            break;
        }
        i += 1 + flen;
    }
}

static int gap_cb(struct ble_gap_event *ev, void *arg);

static void start_scan(void)
{
    struct ble_gap_disc_params p = {
        .itvl = 48,                     // 30 ms in 0.625 ms units
        .window = 48,                   // window == interval: always listening
        .filter_policy = 0,
        .limited = 0,
        .passive = 1,
        .filter_duplicates = 0,         // every advertisement, not one per device
    };
    int rc = ble_gap_disc(BLE_OWN_ADDR_PUBLIC, BLE_HS_FOREVER, &p, gap_cb, NULL);
    if (rc != 0) {
        proto_err("SCAN", "start");
    }
}

static int gap_cb(struct ble_gap_event *ev, void *arg)
{
    if (ev->type == BLE_GAP_EVENT_DISC) {
        const struct ble_gap_disc_desc *d = &ev->disc;
        s_adv++;
        adv_info_t info;
        parse_ad(d->data, d->length_data, &info);

        uint8_t mac[6];
        for (int i = 0; i < 6; i++) {
            mac[i] = d->addr.val[5 - i];  // NimBLE stores little-endian
        }
        rec_t r;
        rec_begin(&r, "B");
        rec_i32(&r, d->rssi);
        rec_mac(&r, mac);
        rec_u32(&r, d->addr.type);
        rec_u32(&r, d->event_type);
        if (info.have_company) {
            rec_hex16(&r, info.company);
        } else {
            rec_empty(&r);
        }
        if (info.have_svc) {
            rec_hex16(&r, info.svc16);
        } else {
            rec_empty(&r);
        }
        rec_hex(&r, info.name, info.name_len);
        rec_end(&r);
    } else if (ev->type == BLE_GAP_EVENT_DISC_COMPLETE) {
        s_restart++;
        start_scan();
    }
    return 0;
}

static void on_sync(void)
{
    start_scan();
}

static void on_reset(int reason)
{
    proto_err("BLE", "reset");
}

static void host_task(void *param)
{
    nimble_port_run();
    nimble_port_freertos_deinit();
}

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }
    proto_init("ble");
    proto_register_counter("adv", &s_adv);
    proto_register_counter("restart", &s_restart);

    ESP_ERROR_CHECK(nimble_port_init());
    ble_hs_cfg.sync_cb = on_sync;
    ble_hs_cfg.reset_cb = on_reset;
    nimble_port_freertos_init(host_task);
}
