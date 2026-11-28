// R1: passive Wi-Fi receiver for the XIAO ESP32-C5.
// Promiscuous mode only; the radio never transmits. Emits W/S/K records (docs/protocol.md).
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_event.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "proto.h"

#define AGG_WINDOW_US   50000
#define AGG_SLOTS       128
#define SSID_SLOTS      96
#define SSID_REPEAT_US  30000000LL
#define MAX_CHANNELS    48

// US channel plan: 2.4 GHz 1-11, 5 GHz UNII-1/2/2e/3.
static const uint8_t CH_24[] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11};
static const uint8_t CH_5[] = {36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124,
                               128, 132, 136, 140, 144, 149, 153, 157, 161, 165};

typedef struct {
    uint8_t addr2[6];
    uint8_t bssid[6];
    int8_t rssi;
    int8_t noise;
    uint8_t ch;
    char kind;
    uint8_t phy;        // bit per PHY_LETTERS entry
    uint16_t dlen;      // bytes, when this is a data frame carrying payload; else 0
    uint8_t ssid_len;   // 0xff = frame carries no SSID element
    char ssid[32];
} pkt_t;

typedef struct {
    bool used;
    uint8_t addr2[6];
    uint8_t bssid[6];
    uint8_t ch;
    int8_t rssi_max;
    int32_t rssi_sum;
    int32_t noise_sum;
    uint16_t n;
    uint16_t nd;        // data frames carrying payload
    uint16_t nc;        // control frames (BAR, BA, PS-Poll, RTS)
    uint32_t dbytes;    // their lengths, MAC header to FCS
    uint8_t kinds;      // bit per kind letter
    uint8_t phy;        // bit per PHY format letter
} agg_t;

typedef struct {
    uint8_t bssid[6];
    int64_t last_sent;
    uint8_t len;
    char ssid[32];
} ssid_t;

static QueueHandle_t s_q;
static volatile uint32_t s_rx, s_qdrop, s_aggfull, s_badaddr, s_ctrl;

static uint8_t s_hop_list[MAX_CHANNELS];
static volatile int s_hop_n;
static volatile uint32_t s_dwell_ms = 200;
static TaskHandle_t s_hop_task;

// Adaptive hopping: each channel's dwell grows with how busy it was on recent visits, so busy channels
// get most of the listening time while quiet ones are still checked every cycle.
#define ADAPT_REF_FPS 25.0f             // traffic frames/s (not beacons) that double the minimum dwell
static volatile bool s_adapt = true;
static volatile uint32_t s_min_ms = 100, s_max_ms = 1000;
static float s_rate[MAX_CHANNELS];      // frames/s per hop-list entry, smoothed; < 0: not visited yet
static volatile uint32_t s_visit_frames;

static const char KIND_LETTERS[] = "BRQDMC";
// PHY formats: 11b, 11a/g, HT (11n), VHT (11ac), HE (11ax).
static const char PHY_LETTERS[] = "bgnax";

static uint8_t phy_bit(unsigned fmt)
{
    switch (fmt) {
    case RX_BB_FORMAT_11B: return 1 << 0;
    case RX_BB_FORMAT_11G: return 1 << 1;
    case RX_BB_FORMAT_HT: return 1 << 2;
    case RX_BB_FORMAT_VHT:
    case RX_BB_FORMAT_VHT_MU: return 1 << 3;
    default: return 1 << 4;              // HE SU/MU/ER SU/TB
    }
}

static int kind_bit(char k)
{
    const char *p = strchr(KIND_LETTERS, k);
    return p ? (int)(p - KIND_LETTERS) : 4;
}

// ---------------------------------------------------------------- receive callback (Wi-Fi task)

static void parse_ssid(const uint8_t *ie, int len, pkt_t *k)
{
    for (int i = 0; i + 2 <= len;) {
        uint8_t tag = ie[i], tlen = ie[i + 1];
        if (i + 2 + tlen > len) {
            return;
        }
        if (tag == 0) {
            k->ssid_len = tlen > 32 ? 32 : tlen;
            memcpy(k->ssid, ie + i + 2, k->ssid_len);
            return;
        }
        i += 2 + tlen;
    }
}

static void sniff_cb(void *buf, wifi_promiscuous_pkt_type_t type)
{
    const wifi_promiscuous_pkt_t *p = buf;
    const uint8_t *f = p->payload;
    int len = p->rx_ctrl.sig_len;
    if (type == WIFI_PKT_CTRL) {
        // Only control frames that name their transmitter: BAR 8, BA 9, PS-Poll 10, RTS 11 (>= 20 B with FCS).
        uint8_t sub = (f[0] >> 4) & 15;
        if (len < 20 || sub < 8 || sub > 11) {
            return;
        }
        s_ctrl++;
    } else if (type != WIFI_PKT_MGMT && type != WIFI_PKT_DATA) {
        return;
    } else if (len < 24) {
        return;
    }
    s_rx++;
    // A transmitter address is never group-addressed or zero; such frames are malformed or misparsed.
    const uint8_t *a2 = f + 10;
    if ((a2[0] & 1) || !(a2[0] | a2[1] | a2[2] | a2[3] | a2[4] | a2[5])) {
        s_badaddr++;
        return;
    }

    pkt_t k = {0};
    k.rssi = p->rx_ctrl.rssi;
    k.noise = p->rx_ctrl.noise_floor;
    k.ch = p->rx_ctrl.channel;
    k.ssid_len = 0xff;
    k.phy = phy_bit(p->rx_ctrl.cur_bb_format);
    memcpy(k.addr2, f + 10, 6);

    uint8_t ftype = (f[0] >> 2) & 3, sub = (f[0] >> 4) & 15;
    if (ftype == 0) {
        memcpy(k.bssid, f + 16, 6);
        switch (sub) {
        case 8: k.kind = 'B'; break;
        case 5: k.kind = 'R'; break;
        case 4: k.kind = 'Q'; break;
        default: k.kind = 'M'; break;
        }
        if ((sub == 8 || sub == 5) && len > 36 + 4) {
            parse_ssid(f + 36, len - 36 - 4, &k);   // fixed fields 12 B, FCS 4 B
        }
    } else if (ftype == 1) {
        k.kind = 'C';                       // the other address is the receiver, not a BSSID: leave it zero
    } else {
        k.kind = 'D';
        if (!(sub & 4)) {                   // subtypes 4-7 and 12-15 carry no payload (Null, QoS Null)
            k.dlen = (uint16_t)len;
        }
        bool to_ds = f[1] & 1, from_ds = f[1] & 2;
        if (!to_ds && !from_ds) {
            memcpy(k.bssid, f + 16, 6);
        } else if (to_ds && !from_ds) {
            memcpy(k.bssid, f + 4, 6);
        } else if (!to_ds && from_ds) {
            memcpy(k.bssid, f + 10, 6);
        }
    }
    if (k.kind != 'B' && k.kind != 'R') {
        s_visit_frames++;                   // traffic, not presence: beacons are constant, so they don't count
    }
    if (xQueueSend(s_q, &k, 0) != pdTRUE) {
        s_qdrop++;
    }
}

// ---------------------------------------------------------------- aggregation + SSIDs

static agg_t s_agg[AGG_SLOTS];
static ssid_t s_ssid[SSID_SLOTS];

static void note_ssid(const pkt_t *k, int64_t now)
{
    if (k->ssid_len == 0xff) {
        return;
    }
    int slot = -1, oldest = 0;
    for (int i = 0; i < SSID_SLOTS; i++) {
        if (memcmp(s_ssid[i].bssid, k->addr2, 6) == 0) {
            slot = i;
            break;
        }
        if (s_ssid[i].last_sent < s_ssid[oldest].last_sent) {
            oldest = i;
        }
    }
    bool blank = true;                   // empty or all-NUL: a hidden network, or a response without a name
    for (int i = 0; i < k->ssid_len; i++) {
        if (k->ssid[i]) {
            blank = false;
            break;
        }
    }
    if (blank && slot >= 0) {
        for (int i = 0; i < s_ssid[slot].len; i++) {
            if (s_ssid[slot].ssid[i]) {
                return;                  // keep the name already known for this BSSID
            }
        }
    }
    bool changed = false;
    if (slot < 0) {
        slot = oldest;
        memcpy(s_ssid[slot].bssid, k->addr2, 6);
        s_ssid[slot].last_sent = 0;
        changed = true;
    } else if (s_ssid[slot].len != k->ssid_len || memcmp(s_ssid[slot].ssid, k->ssid, k->ssid_len)) {
        changed = true;
    }
    s_ssid[slot].len = k->ssid_len;
    memcpy(s_ssid[slot].ssid, k->ssid, k->ssid_len);
    if (changed || now - s_ssid[slot].last_sent > SSID_REPEAT_US) {
        rec_t r;
        rec_begin(&r, "S");
        rec_mac(&r, s_ssid[slot].bssid);
        rec_hex(&r, (const uint8_t *)s_ssid[slot].ssid, s_ssid[slot].len);
        if (rec_end(&r)) {
            s_ssid[slot].last_sent = now;
        }
    }
}

static void add(const pkt_t *k)
{
    int free_slot = -1;
    for (int i = 0; i < AGG_SLOTS; i++) {
        agg_t *a = &s_agg[i];
        if (!a->used) {
            if (free_slot < 0) {
                free_slot = i;
            }
            continue;
        }
        if (a->ch == k->ch && memcmp(a->addr2, k->addr2, 6) == 0) {
            if (k->rssi > a->rssi_max) {
                a->rssi_max = k->rssi;
            }
            a->rssi_sum += k->rssi;
            a->noise_sum += k->noise;
            a->n++;
            if (k->kind == 'C') {
                a->nc++;
            }
            if (k->dlen) {
                a->nd++;
                a->dbytes += k->dlen;
            }
            a->kinds |= 1 << kind_bit(k->kind);
            a->phy |= k->phy;
            if (k->bssid[0] | k->bssid[1] | k->bssid[2] | k->bssid[3] | k->bssid[4] | k->bssid[5]) {
                memcpy(a->bssid, k->bssid, 6);
            }
            return;
        }
    }
    if (free_slot < 0) {
        s_aggfull++;
        return;
    }
    agg_t *a = &s_agg[free_slot];
    memset(a, 0, sizeof *a);
    a->used = true;
    memcpy(a->addr2, k->addr2, 6);
    memcpy(a->bssid, k->bssid, 6);
    a->ch = k->ch;
    a->rssi_max = k->rssi;
    a->rssi_sum = k->rssi;
    a->noise_sum = k->noise;
    a->n = 1;
    a->nd = k->dlen ? 1 : 0;
    a->nc = k->kind == 'C' ? 1 : 0;
    a->dbytes = k->dlen;
    a->kinds = 1 << kind_bit(k->kind);
    a->phy = k->phy;
}

static void flush(int64_t t_window_end)
{
    for (int i = 0; i < AGG_SLOTS; i++) {
        agg_t *a = &s_agg[i];
        if (!a->used) {
            continue;
        }
        char kinds[7];
        int nk = 0;
        for (int b = 0; b < 6; b++) {
            if (a->kinds & (1 << b)) {
                kinds[nk++] = KIND_LETTERS[b];
            }
        }
        kinds[nk] = '\0';
        char phy[6];
        int np = 0;
        for (int b = 0; b < 5; b++) {
            if (a->phy & (1 << b)) {
                phy[np++] = PHY_LETTERS[b];
            }
        }
        phy[np] = '\0';
        rec_t r;
        rec_begin_at(&r, "W", t_window_end);
        rec_u32(&r, a->ch);
        rec_i32(&r, a->rssi_max);
        rec_i32(&r, (a->rssi_sum - (int32_t)a->n / 2) / (int32_t)a->n);
        rec_u32(&r, a->n);
        rec_i32(&r, a->noise_sum / (int32_t)a->n);
        rec_str(&r, kinds);
        rec_mac(&r, a->addr2);
        rec_mac(&r, a->bssid);
        rec_u32(&r, a->nd);
        rec_u32(&r, a->dbytes);
        rec_str(&r, phy);
        rec_u32(&r, a->nc);
        rec_end(&r);
        a->used = false;
    }
}

static void agg_task(void *arg)
{
    int64_t window_end = esp_timer_get_time() + AGG_WINDOW_US;
    pkt_t k;
    for (;;) {
        int64_t now = esp_timer_get_time();
        TickType_t wait = 0;
        if (window_end > now) {
            wait = pdMS_TO_TICKS((window_end - now) / 1000) + 1;
        }
        if (xQueueReceive(s_q, &k, wait) == pdTRUE) {
            add(&k);
            note_ssid(&k, esp_timer_get_time());
        }
        now = esp_timer_get_time();
        if (now >= window_end) {
            flush(window_end);
            window_end += AGG_WINDOW_US;
            if (window_end < now) {
                window_end = now + AGG_WINDOW_US;
            }
        }
    }
}

// ---------------------------------------------------------------- channel control

static void tune(uint8_t ch)
{
    esp_err_t err = esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
    if (err != ESP_OK) {
        char reason[24];
        snprintf(reason, sizeof reason, "tune-failed-%u", ch);
        proto_err("CH", reason);
        return;
    }
    rec_t r;
    rec_begin(&r, "K");
    rec_u32(&r, ch);
    rec_end(&r);
}

static uint32_t dwell_for(int i)
{
    if (!s_adapt) {
        return s_dwell_ms;
    }
    uint32_t lo = s_min_ms, hi = s_max_ms;
    float r = s_rate[i];
    if (r < 0.0f) {
        return lo * 3 < hi ? lo * 3 : hi;               // first visit: a medium look
    }
    float d = (float)lo * (1.0f + r / ADAPT_REF_FPS);
    return d > (float)hi ? hi : (uint32_t)d;
}

static void reset_rates(void)
{
    for (int i = 0; i < MAX_CHANNELS; i++) {
        s_rate[i] = -1.0f;
    }
}

static void hop_task(void *arg)
{
    int idx = 0;
    for (;;) {
        int n = s_hop_n;
        if (n <= 0) {
            ulTaskNotifyTake(pdTRUE, portMAX_DELAY);    // parked: wait for a new HOP command
            idx = 0;
            continue;
        }
        if (idx >= n) {
            idx = 0;
        }
        int i = idx++;
        uint32_t dwell = dwell_for(i);
        tune(s_hop_list[i]);
        s_visit_frames = 0;
        int64_t t0 = esp_timer_get_time();
        if (ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(dwell))) {
            idx = 0;                                    // list changed: restart from its start
            continue;
        }
        float secs = (float)(esp_timer_get_time() - t0) / 1e6f;
        if (secs > 0.01f) {
            float r = (float)s_visit_frames / secs;
            s_rate[i] = s_rate[i] < 0.0f ? r : 0.5f * s_rate[i] + 0.5f * r;
        }
    }
}

static int append(uint8_t *list, int n, const uint8_t *src, int m)
{
    for (int i = 0; i < m && n < MAX_CHANNELS; i++) {
        list[n++] = src[i];
    }
    return n;
}

static void cmd_ch(int argc, char **argv)
{
    if (argc != 2) {
        proto_err("CH", "usage");
        return;
    }
    int ch = atoi(argv[1]);
    if (ch < 1 || ch > 177) {
        proto_err("CH", "range");
        return;
    }
    s_hop_n = 0;
    xTaskNotifyGive(s_hop_task);
    tune((uint8_t)ch);
    proto_ack(argc, argv);
}

// "ALL", "24", "5" or a list like 1:6:11 -> channels; returns the count (0: bad list).
static int parse_list(char *arg, uint8_t *list)
{
    int n = 0;
    if (!strcmp(arg, "ALL") || !strcmp(arg, "24")) {
        n = append(list, n, CH_24, sizeof CH_24);
    }
    if (!strcmp(arg, "ALL") || !strcmp(arg, "5")) {
        n = append(list, n, CH_5, sizeof CH_5);
    }
    if (n == 0) {
        for (char *p = arg; *p && n < MAX_CHANNELS;) {
            int ch = atoi(p);
            if (ch >= 1 && ch <= 177) {
                list[n++] = (uint8_t)ch;
            }
            char *colon = strchr(p, ':');
            if (!colon) {
                break;
            }
            p = colon + 1;
        }
    }
    return n;
}

static void set_hop(const uint8_t *list, int n)
{
    s_hop_n = 0;
    memcpy(s_hop_list, list, n);
    reset_rates();
    s_hop_n = n;
    xTaskNotifyGive(s_hop_task);
}

// HOP,<dwell_ms>,<list>: fixed dwell on every channel.
static void cmd_hop(int argc, char **argv)
{
    if (argc != 3) {
        proto_err("HOP", "usage");
        return;
    }
    int dwell = atoi(argv[1]);
    if (dwell < 20 || dwell > 60000) {
        proto_err("HOP", "dwell");
        return;
    }
    uint8_t list[MAX_CHANNELS];
    int n = parse_list(argv[2], list);
    if (n == 0) {
        proto_err("HOP", "list");
        return;
    }
    s_adapt = false;
    s_dwell_ms = dwell;
    set_hop(list, n);
    proto_ack(argc, argv);
}

// AHOP,<min_ms>,<max_ms>,<list>: adaptive dwell, from min_ms on a quiet channel up to max_ms on a busy one.
static void cmd_ahop(int argc, char **argv)
{
    if (argc != 4) {
        proto_err("AHOP", "usage");
        return;
    }
    int lo = atoi(argv[1]), hi = atoi(argv[2]);
    if (lo < 20 || hi < lo || hi > 60000) {
        proto_err("AHOP", "dwell");
        return;
    }
    uint8_t list[MAX_CHANNELS];
    int n = parse_list(argv[3], list);
    if (n == 0) {
        proto_err("AHOP", "list");
        return;
    }
    s_min_ms = lo;
    s_max_ms = hi;
    s_adapt = true;
    set_hop(list, n);
    proto_ack(argc, argv);
}

// ---------------------------------------------------------------- startup

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ESP_ERROR_CHECK(nvs_flash_init());
    }
    proto_init("wifi");
    proto_register_counter("rx", &s_rx);
    proto_register_counter("qdrop", &s_qdrop);
    proto_register_counter("aggfull", &s_aggfull);
    proto_register_counter("badaddr", &s_badaddr);
    proto_register_counter("ctrl", &s_ctrl);
    proto_register_cmd("CH", cmd_ch);
    proto_register_cmd("HOP", cmd_hop);
    proto_register_cmd("AHOP", cmd_ahop);

    // Give the host a moment to attach and see H before the radio starts (also eases debugging).
    vTaskDelay(pdMS_TO_TICKS(2000));

    s_q = xQueueCreate(512, sizeof(pkt_t));
    xTaskCreate(agg_task, "agg", 6144, NULL, 6, NULL);

    ESP_ERROR_CHECK(esp_event_loop_create_default());
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_country_code("US", false));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_NULL));
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_band_mode(WIFI_BAND_MODE_AUTO);

    wifi_promiscuous_filter_t filt = {
        .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT | WIFI_PROMIS_FILTER_MASK_DATA | WIFI_PROMIS_FILTER_MASK_CTRL,
    };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_filter(&filt));
    // Control frames are sent in legacy format even when the data around them is too fast or too wide
    // for this one-chain radio, so they show traffic that the data frames hide.
    wifi_promiscuous_filter_t cfilt = {
        .filter_mask = WIFI_PROMIS_CTRL_FILTER_MASK_BAR | WIFI_PROMIS_CTRL_FILTER_MASK_BA |
                       WIFI_PROMIS_CTRL_FILTER_MASK_PSPOLL | WIFI_PROMIS_CTRL_FILTER_MASK_RTS,
    };
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_ctrl_filter(&cfilt));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(sniff_cb));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));

    // Default: every US channel, adaptive 100-1000 ms (AHOP,100,1000,ALL), until the host says otherwise.
    reset_rates();
    int n = append(s_hop_list, 0, CH_24, sizeof CH_24);
    n = append(s_hop_list, n, CH_5, sizeof CH_5);
    s_hop_n = n;
    xTaskCreate(hop_task, "hop", 3072, NULL, 7, &s_hop_task);
}
