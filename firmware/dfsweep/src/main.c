/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * dfsweep (R3/R4, rx_id cell-lo / cell-hi): RF power of cellular downlink
 * carriers and of the 2.4 GHz ISM band on a XIAO ESP32-S3 with esp-sdr, as
 * C and E records (docs/protocol.md) over USB CDC-ACM.
 *
 * One measurement loop on the main thread: an optional continuous survey
 * (E records), the carrier list (C records) and the ISM band (E records).
 * Commands arrive on the protocol's reader thread; the ones that touch the
 * radio (SURVEY, GAIN) are queued to the loop and run between two steps.
 */

#include <errno.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include <zephyr/app_version.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/util.h>

#include <esp_sdr/esp_sdr.h>
#include <soc/rtc_cntl_reg.h>

#include "dsp.h"
#include "proto.h"

#define RATE_SURVEY (IS_ENABLED(CONFIG_APP_SURVEY_40MSPS) ? ESP_SDR_RATE_40MSPS : ESP_SDR_RATE_80MSPS)
#define RATE_ISM    ESP_SDR_RATE_40MSPS
#define HALF_SPAN   ((uint32_t)CONFIG_APP_HALF_SPAN_KHZ * 1000U)
#define GUARD       CONFIG_APP_DC_GUARD_BINS
#define BIN_HZ      1000000U
#define HZ_PER_MHZ         1000000LL
/* E records stay below the 255-byte line limit with at most 32 bins (3 x 64 hex digits). */
#define E_MAX_BINS   32
#define MAX_CARRIERS 16
#define ISM_LO_MHZ   2400U
#define ISM_HI_MHZ   2484U /* 2483.5 rounded up to whole bins */
/* A carrier piece fits one capture with room for the LO's rounding to 1 MHz. */
#define PIECE_MAX_HZ ((int64_t)HALF_SPAN * 2 - 2 * HZ_PER_MHZ)
#define MAX_STEP_MHZ (2U * CONFIG_APP_HALF_SPAN_KHZ / 1000U)
#define LOOP_PRIO    K_PRIO_PREEMPT(8)

BUILD_ASSERT(CONFIG_APP_SAMPLES % DSP_NFFT == 0, "APP_SAMPLES must be a multiple of 256");
BUILD_ASSERT(CONFIG_APP_TDD_BURSTS <= 16, "TDD burst table");

struct carrier {
	uint32_t f_khz, bw_khz;
};

/* What the loop does; written by commands, read by the loop at each step. */
static K_MUTEX_DEFINE(cfg_lock);
static struct {
	struct carrier list[MAX_CARRIERS];
	int n;
	bool sweep, ism, scan;
	uint32_t scan_start, scan_stop, scan_step;
	bool duty_fixed;
	int duty_dbfs;
} cfg = {
	/* Whole US downlink bands, as a start: PCS, AWS-1/3, B41/n41. */
	.list = {{1962500, 65000}, {2155000, 90000}, {2593000, 194000}},
	.n = 3,
	.sweep = false,
	.ism = IS_ENABLED(CONFIG_APP_ISM_AT_BOOT),
	.scan = IS_ENABLED(CONFIG_APP_SCAN_AT_BOOT),
	.scan_start = CONFIG_APP_SCAN_START_MHZ,
	.scan_stop = CONFIG_APP_SCAN_STOP_MHZ,
	.scan_step = CONFIG_APP_SCAN_STEP_MHZ,
};

enum job_type {
	JOB_SURVEY,
	JOB_GAIN,
};

struct job {
	enum job_type type;
	int32_t a, b, c;
};
K_MSGQ_DEFINE(jobs, sizeof(struct job), 4, 4);

/* N counters. */
static volatile uint32_t c_steps, c_sps, c_caps, c_tune_err, c_cap_err, c_tune_us, c_dsp_us,
	c_cyc_ms;

static volatile bool radio_ok;
static uint32_t cur_mhz;
static int cur_ret = -EAGAIN;

/* Noise floor per rate (dB per 1 MHz bin), for the duty threshold. */
static struct {
	bool valid;
	float db;
} floor_est[2];

static struct dsp_bins bins;
static float psd[DSP_NFFT];

/* ---------------------------------------------------------------- radio */

static bool overlaps_tdd(int64_t lo_hz, int64_t hi_hz)
{
	return hi_hz > (int64_t)CONFIG_APP_TDD_LO_MHZ * HZ_PER_MHZ &&
	       lo_hz < (int64_t)CONFIG_APP_TDD_HI_MHZ * HZ_PER_MHZ;
}

static int tune(uint32_t mhz)
{
	if (mhz == cur_mhz) {
		return cur_ret;
	}
	uint32_t t0 = k_cycle_get_32();
	int ret = esp_sdr_set_freq(mhz);

	c_tune_us = k_cyc_to_us_floor32(k_cycle_get_32() - t0);
	cur_mhz = mhz;
	cur_ret = ret;
	if (ret != 0) {
		/* -ERANGE: the VCO left its window, the PLL may not lock. Not measured. */
		c_tune_err++;
	}
	return ret;
}

static int capture(enum esp_sdr_rate rate, struct esp_sdr_rx_burst *b)
{
	int ret = esp_sdr_rx_capture(rate, CONFIG_APP_SAMPLES, b);

	c_caps++;
	if (ret != 0) {
		c_cap_err++;
	}
	return ret;
}

static int rate_slot(enum esp_sdr_rate rate)
{
	return rate == ESP_SDR_RATE_40MSPS ? 1 : 0;
}

static float db_to_lin(float db)
{
	return powf(10.0f, db / 10.0f);
}

static float duty_threshold(enum esp_sdr_rate rate)
{
	int slot = rate_slot(rate);
	bool fixed;
	int dbfs;

	k_mutex_lock(&cfg_lock, K_FOREVER);
	fixed = cfg.duty_fixed;
	dbfs = cfg.duty_dbfs;
	k_mutex_unlock(&cfg_lock);
	if (fixed) {
		return db_to_lin((float)dbfs);
	}
	if (!floor_est[slot].valid) {
		/* The first step after boot or a gain change has no floor yet: duty 0. */
		return INFINITY;
	}
	return db_to_lin(floor_est[slot].db + (float)CONFIG_APP_DUTY_MARGIN_DB);
}

/*
 * Floor tracker: the 25th percentile of a step's bin means. It follows a
 * lower value at once and rises by at most 0.05 dB per step, so a band that
 * is busy end to end does not drag it up.
 */
static void floor_update(enum esp_sdr_rate rate, const struct dsp_bins *b)
{
	float v[DSP_MAX_BINS];
	int n = 0, slot = rate_slot(rate);

	for (int i = 0; i < b->n; i++) {
		float p = dsp_bin_mean(b, i);

		if (p >= 0.0f) {
			float d = dsp_db(p);
			int j = n++;

			/* Insertion sort, at most 48 values. */
			while (j > 0 && v[j - 1] > d) {
				v[j] = v[j - 1];
				j--;
			}
			v[j] = d;
		}
	}
	if (n == 0) {
		return;
	}
	float q = v[n / 4];

	if (!floor_est[slot].valid || q < floor_est[slot].db) {
		floor_est[slot].db = q;
		floor_est[slot].valid = true;
	} else {
		floor_est[slot].db += MIN(q - floor_est[slot].db, 0.05f);
	}
}

/* ---------------------------------------------------------------- records */

/* Mean and peak: 2 * (dBFS + 128), 1 to 255 (-127.5 to -0.5 dBFS); 0 is no data. */
static uint8_t enc_db(float p)
{
	if (p < 0.0f) {
		return 0;
	}
	float v = 2.0f * (dsp_db(p) + 128.0f) + 0.5f;

	return (uint8_t)CLAMP(v, 1.0f, 255.0f);
}

/* Duty: fraction of FFT segments above the threshold, 0 to 255 for 0 to 1. */
static uint8_t enc_duty(float d)
{
	return (uint8_t)CLAMP(d * 255.0f + 0.5f, 0.0f, 255.0f);
}

static void emit_e(int64_t t_us, uint32_t f0_mhz, const struct dsp_bins *b)
{
	int nrec = DIV_ROUND_UP(b->n, E_MAX_BINS);
	int per = nrec ? DIV_ROUND_UP(b->n, nrec) : 0;

	for (int start = 0; start < b->n; start += per) {
		int cnt = MIN(per, b->n - start);
		uint8_t mean[E_MAX_BINS], peak[E_MAX_BINS], duty[E_MAX_BINS];
		rec_t r;

		for (int i = 0; i < cnt; i++) {
			mean[i] = enc_db(dsp_bin_mean(b, start + i));
			peak[i] = enc_db(dsp_bin_peak(b, start + i));
			duty[i] = mean[i] ? enc_duty(dsp_bin_duty(b, start + i)) : 0U;
		}
		rec_begin_at(&r, "E", t_us);
		rec_u32(&r, (f0_mhz + (uint32_t)start) * 1000U);
		rec_u32(&r, BIN_HZ / 1000U);
		rec_u32(&r, (uint32_t)cnt);
		rec_hex(&r, mean, (size_t)cnt);
		rec_hex(&r, peak, (size_t)cnt);
		rec_hex(&r, duty, (size_t)cnt);
		rec_end(&r);
	}
}

/* ---------------------------------------------------------------- steps */

/*
 * One LO position, E records for [w0, w1) MHz: @p bursts captures, every FFT
 * segment of every burst feeds the mean, peak and duty of each 1 MHz bin.
 */
static void e_step(uint32_t lo_mhz, enum esp_sdr_rate rate, uint32_t w0, uint32_t w1, int bursts)
{
	uint32_t rate_hz = esp_sdr_rx_rate_hz(rate);
	struct esp_sdr_rx_burst burst;
	struct dsp_burst_stats st;
	int64_t t0 = -1;

	if (w1 <= w0 || tune(lo_mhz) != 0) {
		return;
	}
	dsp_bins_setup(&bins, (int64_t)lo_mhz * HZ_PER_MHZ, rate_hz, (int64_t)w0 * HZ_PER_MHZ, BIN_HZ,
		       (int)(w1 - w0), HALF_SPAN, GUARD);
	for (int j = 0; j < bursts; j++) {
		if (capture(rate, &burst) != 0) {
			continue;
		}
		if (t0 < 0) {
			t0 = proto_now_us();
		}
		uint32_t d0 = k_cycle_get_32();

		dsp_burst(burst.words, burst.count, psd, &st, &bins);
		dsp_bins_eval(&bins, duty_threshold(rate));
		c_dsp_us = k_cyc_to_us_floor32(k_cycle_get_32() - d0);
	}
	if (bins.segments == 0U) {
		return;
	}
	floor_update(rate, &bins);
	emit_e(t0, w0, &bins);
	c_steps++;
}

static void survey(uint32_t start, uint32_t stop, uint32_t step);

static void service_jobs(void);

static void survey_steps(uint32_t start, uint32_t stop, uint32_t step, bool serve)
{
	enum esp_sdr_rate rate = RATE_SURVEY;

	for (uint32_t w0 = start; w0 < stop; w0 += step) {
		uint32_t w1 = MIN(w0 + step, stop);
		uint32_t lo = w0 + (w1 - w0) / 2U;
		bool tdd = overlaps_tdd((int64_t)w0 * HZ_PER_MHZ, (int64_t)w1 * HZ_PER_MHZ);

		e_step(lo, rate, w0, w1, tdd ? CONFIG_APP_TDD_SURVEY_BURSTS : 1);
		if (serve) {
			service_jobs();
		}
	}
}

static void survey(uint32_t start, uint32_t stop, uint32_t step)
{
	survey_steps(start, stop, step, false);
}

static void ism_steps(void)
{
	uint32_t c1 = CONFIG_APP_ISM_CENTRE1_MHZ, c2 = CONFIG_APP_ISM_CENTRE2_MHZ;
	uint32_t split = (c1 + c2 + 1U) / 2U;

	e_step(c1, RATE_ISM, ISM_LO_MHZ, split, 1);
	e_step(c2, RATE_ISM, split, ISM_HI_MHZ, 1);
}

static int cmp_float(const void *a, const void *b)
{
	float x = *(const float *)a, y = *(const float *)b;

	return (x > y) - (x < y);
}

/*
 * Power of one carrier: split into pieces that fit one capture, each piece's
 * band power from the Welch spectrum without the DC guard bins. In the TDD
 * band each piece takes CONFIG_APP_TDD_BURSTS bursts (spread over about
 * 20 ms by the processing between them) and keeps their
 * CONFIG_APP_TDD_PERCENTILE percentile, so downlink slots count and
 * guard/uplink gaps do not pull the value down.
 */
static void c_carrier(const struct carrier *c)
{
	int64_t lo = (int64_t)c->f_khz * 1000 - (int64_t)c->bw_khz * 500;
	int64_t hi = lo + (int64_t)c->bw_khz * 1000;
	bool tdd = overlaps_tdd(lo, hi);
	int bursts = tdd ? CONFIG_APP_TDD_BURSTS : 1;
	int pieces = (int)DIV_ROUND_UP(hi - lo, PIECE_MAX_HZ);
	enum esp_sdr_rate rate = RATE_SURVEY;
	uint32_t rate_hz = esp_sdr_rx_rate_hz(rate);
	uint32_t clipped = 0;
	float total = 0.0f;
	int64_t t0 = -1;

	for (int p = 0; p < pieces; p++) {
		int64_t plo = lo + (hi - lo) * p / pieces, phi = lo + (hi - lo) * (p + 1) / pieces;
		uint32_t lo_mhz = (uint32_t)(((plo + phi) / 2 + HZ_PER_MHZ / 2) / HZ_PER_MHZ);
		struct esp_sdr_rx_burst burst;
		struct dsp_burst_stats st;
		float pw[16];
		int m = 0;

		if (tune(lo_mhz) != 0) {
			return;
		}
		for (int j = 0; j < bursts; j++) {
			float cover;

			if (capture(rate, &burst) != 0) {
				continue;
			}
			if (t0 < 0) {
				t0 = proto_now_us();
			}
			uint32_t d0 = k_cycle_get_32();

			dsp_burst(burst.words, burst.count, psd, &st, NULL);
			float v = dsp_band_power(psd, (int64_t)lo_mhz * HZ_PER_MHZ, rate_hz, plo, phi,
						 HALF_SPAN, GUARD, &cover);

			c_dsp_us = k_cyc_to_us_floor32(k_cycle_get_32() - d0);
			clipped = MAX(clipped, st.clipped);
			if (v >= 0.0f) {
				pw[m++] = v;
			}
		}
		if (m == 0) {
			return;
		}
		if (m > 1) {
			qsort(pw, (size_t)m, sizeof(pw[0]), cmp_float);
		}
		int idx = (int)DIV_ROUND_UP(CONFIG_APP_TDD_PERCENTILE * m, 100) - 1;

		total += pw[CLAMP(idx, 0, m - 1)];
		c_steps++;
	}

	rec_t r;
	float db = dsp_db(total);

	rec_begin_at(&r, "C", t0);
	rec_u32(&r, c->f_khz);
	rec_u32(&r, c->bw_khz);
	rec_fixed1(&r, (int32_t)(db * 10.0f + (db < 0.0f ? -0.5f : 0.5f)));
	rec_i32(&r, esp_sdr_rx_get_gain());
	rec_u32(&r, clipped);
	rec_end(&r);
}

/* ---------------------------------------------------------------- gain */

static int apply_gain(int idx)
{
	int ret;

	if (idx >= 0 && !IS_ENABLED(CONFIG_ESP_SDR_RFTEST)) {
		return -ENOTSUP;
	}
	if (idx > esp_sdr_rx_gain_max()) {
		return -EINVAL;
	}
	ret = esp_sdr_rx_set_gain(idx);
	if (ret == 0) {
		/* New gain, new floor. */
		floor_est[0].valid = floor_est[1].valid = false;
	}
	return ret;
}

/* ---------------------------------------------------------------- jobs (loop thread) */

static void ack_survey(const struct job *j)
{
	rec_t r;

	rec_begin(&r, "ACK");
	rec_str(&r, "SURVEY");
	rec_u32(&r, (uint32_t)j->a);
	rec_u32(&r, (uint32_t)j->b);
	rec_u32(&r, (uint32_t)j->c);
	rec_end(&r);
}

static void service_jobs(void)
{
	struct job j;

	while (k_msgq_get(&jobs, &j, K_NO_WAIT) == 0) {
		switch (j.type) {
		case JOB_SURVEY:
			survey((uint32_t)j.a, (uint32_t)j.b, (uint32_t)j.c);
			ack_survey(&j);
			break;
		case JOB_GAIN: {
			int ret = apply_gain(j.a);

			if (ret == 0) {
				rec_t r;

				rec_begin(&r, "ACK");
				rec_str(&r, "GAIN");
				if (j.a < 0) {
					rec_str(&r, "auto");
				} else {
					rec_i32(&r, j.a);
				}
				rec_end(&r);
			} else {
				proto_err("GAIN", ret == -ENOTSUP ? "notsup" : "range");
			}
			break;
		}
		}
	}
}

/* ---------------------------------------------------------------- commands (reader thread) */

static bool parse_u32(const char *s, uint32_t *out)
{
	char *end;
	unsigned long v;

	if (s == NULL || *s == '\0') {
		return false;
	}
	v = strtoul(s, &end, 10);
	if (*end != '\0' || v > UINT32_MAX) {
		return false;
	}
	*out = (uint32_t)v;
	return true;
}

static bool parse_onoff(const char *s, bool *out)
{
	if (strcmp(s, "on") == 0) {
		*out = true;
		return true;
	}
	if (strcmp(s, "off") == 0) {
		*out = false;
		return true;
	}
	return false;
}

/* Survey arguments: start, stop MHz [, step MHz]. */
static bool parse_range(int argc, char **argv, uint32_t *start, uint32_t *stop, uint32_t *step)
{
	*step = CONFIG_APP_SCAN_STEP_MHZ;
	if (argc < 3 || argc > 4 || !parse_u32(argv[1], start) || !parse_u32(argv[2], stop) ||
	    (argc == 4 && !parse_u32(argv[3], step))) {
		return false;
	}
	return *start >= ESP_SDR_FREQ_MIN_MHZ && *stop <= ESP_SDR_FREQ_MAX_MHZ && *start < *stop &&
	       *step >= 1U && *step <= MAX_STEP_MHZ;
}

static void cmd_survey(int argc, char **argv)
{
	struct job j = {.type = JOB_SURVEY};
	uint32_t start, stop, step;

	if (!parse_range(argc, argv, &start, &stop, &step)) {
		proto_err("SURVEY", "args");
		return;
	}
	if (!radio_ok) {
		proto_err("SURVEY", "noradio");
		return;
	}
	j.a = (int32_t)start;
	j.b = (int32_t)stop;
	j.c = (int32_t)step;
	/* ACK comes from the loop once the last step's E records are out. */
	if (k_msgq_put(&jobs, &j, K_NO_WAIT) != 0) {
		proto_err("SURVEY", "busy");
	}
}

static void cmd_scan(int argc, char **argv)
{
	uint32_t start, stop, step;
	bool on;

	if (argc == 2 && parse_onoff(argv[1], &on)) {
		k_mutex_lock(&cfg_lock, K_FOREVER);
		cfg.scan = on;
		k_mutex_unlock(&cfg_lock);
	} else if (parse_range(argc, argv, &start, &stop, &step)) {
		k_mutex_lock(&cfg_lock, K_FOREVER);
		cfg.scan_start = start;
		cfg.scan_stop = stop;
		cfg.scan_step = step;
		cfg.scan = true;
		k_mutex_unlock(&cfg_lock);
	} else {
		proto_err("SCAN", "args");
		return;
	}
	proto_ack(argc, argv);
}

/* LIST,<f_khz>:<bw_khz>,...   LIST,+,<f_khz>:<bw_khz>,... appends   LIST alone clears. */
static void cmd_list(int argc, char **argv)
{
	struct carrier tmp[MAX_CARRIERS];
	bool append = argc >= 2 && strcmp(argv[1], "+") == 0;
	int first = append ? 2 : 1, n = 0;
	rec_t r;

	for (int i = first; i < argc; i++) {
		char *colon = strchr(argv[i], ':');
		uint32_t f, bw;

		if (colon == NULL || n >= MAX_CARRIERS) {
			proto_err("LIST", n >= MAX_CARRIERS ? "full" : "args");
			return;
		}
		*colon = '\0';
		if (!parse_u32(argv[i], &f) || !parse_u32(colon + 1, &bw) ||
		    f < ESP_SDR_FREQ_MIN_MHZ * 1000U || f > ESP_SDR_FREQ_MAX_MHZ * 1000U ||
		    bw < 1U || bw > 200000U) {
			proto_err("LIST", "args");
			return;
		}
		tmp[n].f_khz = f;
		tmp[n].bw_khz = bw;
		n++;
	}
	k_mutex_lock(&cfg_lock, K_FOREVER);
	if (append && cfg.n + n > MAX_CARRIERS) {
		k_mutex_unlock(&cfg_lock);
		proto_err("LIST", "full");
		return;
	}
	if (!append) {
		cfg.n = 0;
	}
	memcpy(&cfg.list[cfg.n], tmp, (size_t)n * sizeof(tmp[0]));
	cfg.n += n;
	n = cfg.n;
	k_mutex_unlock(&cfg_lock);

	/* The list itself may not fit an ACK line: the count instead. */
	rec_begin(&r, "ACK");
	rec_str(&r, "LIST");
	rec_u32(&r, (uint32_t)n);
	rec_end(&r);
}

static void cmd_onoff(int argc, char **argv, bool *flag)
{
	bool on;

	if (argc != 2 || !parse_onoff(argv[1], &on)) {
		proto_err(argv[0], "args");
		return;
	}
	k_mutex_lock(&cfg_lock, K_FOREVER);
	*flag = on;
	k_mutex_unlock(&cfg_lock);
	proto_ack(argc, argv);
}

static void cmd_sweep(int argc, char **argv)
{
	cmd_onoff(argc, argv, &cfg.sweep);
}

static void cmd_ism(int argc, char **argv)
{
	cmd_onoff(argc, argv, &cfg.ism);
}

static void cmd_gain(int argc, char **argv)
{
	struct job j = {.type = JOB_GAIN};
	uint32_t idx;

	if (argc == 2 && strcmp(argv[1], "auto") == 0) {
		j.a = ESP_SDR_RX_GAIN_AUTO;
	} else if (argc == 2 && parse_u32(argv[1], &idx) && idx <= 127U) {
		j.a = (int32_t)idx;
	} else {
		proto_err("GAIN", "args");
		return;
	}
	if (!radio_ok) {
		proto_err("GAIN", "noradio");
		return;
	}
	if (k_msgq_put(&jobs, &j, K_NO_WAIT) != 0) {
		proto_err("GAIN", "busy");
	}
}

static void cmd_role(int argc, char **argv)
{
	static const char *const roles[] = {"cell-lo", "cell-hi"};

	for (size_t i = 0; argc == 2 && i < ARRAY_SIZE(roles); i++) {
		if (strcmp(argv[1], roles[i]) == 0) {
			proto_set_rx_id(roles[i]);
			proto_ack(argc, argv);
			proto_send_hello();
			return;
		}
	}
	proto_err("ROLE", "args");
}

/* DUTY,auto: tracked floor + margin.  DUTY,<dBFS>: fixed threshold per 1 MHz bin, e.g. -70. */
static void cmd_duty(int argc, char **argv)
{
	char *end;
	long v;

	if (argc == 2 && strcmp(argv[1], "auto") == 0) {
		k_mutex_lock(&cfg_lock, K_FOREVER);
		cfg.duty_fixed = false;
		k_mutex_unlock(&cfg_lock);
		proto_ack(argc, argv);
		return;
	}
	if (argc == 2) {
		v = strtol(argv[1], &end, 10);
		if (argv[1][0] != '\0' && *end == '\0' && v >= -150 && v <= 10) {
			k_mutex_lock(&cfg_lock, K_FOREVER);
			cfg.duty_fixed = true;
			cfg.duty_dbfs = (int)v;
			k_mutex_unlock(&cfg_lock);
			proto_ack(argc, argv);
			return;
		}
	}
	proto_err("DUTY", "args");
}

/*
 * USJ: hand the USB PHY to the USB-Serial-JTAG (as apps/common's "usj"
 * shell command), so esptool can reset and flash without the BOOT button.
 * The next boot of this image takes the port back.
 */
static void usj_handler(struct k_work *work)
{
	ARG_UNUSED(work);
	REG_SET_BIT(RTC_CNTL_USB_CONF_REG, RTC_CNTL_SW_HW_USB_PHY_SEL);
	REG_CLR_BIT(RTC_CNTL_USB_CONF_REG, RTC_CNTL_SW_USB_PHY_SEL);
}
static K_WORK_DELAYABLE_DEFINE(usj_work, usj_handler);

static void cmd_usj(int argc, char **argv)
{
	proto_ack(argc, argv);
	/* After the ACK has left over CDC-ACM. */
	k_work_schedule(&usj_work, K_MSEC(200));
}

/* ---------------------------------------------------------------- main */

static bool radio_init(void)
{
	int ret = esp_sdr_init();

	if (ret != 0) {
		printk("dfsweep: esp_sdr_init failed (%d)\n", ret);
		return false;
	}
	ret = esp_sdr_rx_set_bandwidth(CONFIG_APP_RX_BW_MHZ);
	if (ret != 0) {
		printk("dfsweep: bandwidth %d MHz rejected (%d)\n", CONFIG_APP_RX_BW_MHZ, ret);
	}
	if (CONFIG_APP_RX_GAIN >= 0 && IS_ENABLED(CONFIG_ESP_SDR_RFTEST) &&
	    esp_sdr_rx_gain_max() > 0) {
		ret = apply_gain(MIN(CONFIG_APP_RX_GAIN, esp_sdr_rx_gain_max()));
		if (ret != 0) {
			printk("dfsweep: fixed gain failed (%d), AGC\n", ret);
		}
	}
	printk("dfsweep: radio ready, gain %d (max %d)\n", esp_sdr_rx_get_gain(),
	       esp_sdr_rx_gain_max());
	return true;
}

int main(void)
{
	int64_t mark_ms = k_uptime_get();
	uint32_t mark_steps = 0;

	printk("dfsweep %s\n", APP_VERSION_STRING);
	k_thread_priority_set(k_current_get(), LOOP_PRIO);
	dsp_init();

	proto_register_cmd("SURVEY", cmd_survey);
	proto_register_cmd("SCAN", cmd_scan);
	proto_register_cmd("LIST", cmd_list);
	proto_register_cmd("SWEEP", cmd_sweep);
	proto_register_cmd("ISM", cmd_ism);
	proto_register_cmd("GAIN", cmd_gain);
	proto_register_cmd("ROLE", cmd_role);
	proto_register_cmd("DUTY", cmd_duty);
	proto_register_cmd("USJ", cmd_usj);
	proto_register_counter("steps", &c_steps);
	proto_register_counter("sps", &c_sps);
	proto_register_counter("caps", &c_caps);
	proto_register_counter("tune_err", &c_tune_err);
	proto_register_counter("cap_err", &c_cap_err);
	proto_register_counter("tune_us", &c_tune_us);
	proto_register_counter("dsp_us", &c_dsp_us);
	proto_register_counter("cyc_ms", &c_cyc_ms);
	proto_init("cell-hi");

	radio_ok = radio_init();
	if (!radio_ok) {
		/* Records and commands keep working; nothing is measured (cap_err stays 0). */
		for (;;) {
			k_sleep(K_FOREVER);
		}
	}

	for (;;) {
		int64_t c0 = k_uptime_get();
		struct carrier list[MAX_CARRIERS];
		bool scan, sweep, ism, any;
		uint32_t start, stop, step;
		int n;

		service_jobs();
		k_mutex_lock(&cfg_lock, K_FOREVER);
		scan = cfg.scan;
		sweep = cfg.sweep;
		ism = cfg.ism;
		start = cfg.scan_start;
		stop = cfg.scan_stop;
		step = cfg.scan_step;
		n = cfg.n;
		memcpy(list, cfg.list, (size_t)n * sizeof(list[0]));
		k_mutex_unlock(&cfg_lock);

		any = scan || (sweep && n > 0) || ism;
		if (scan) {
			survey_steps(start, stop, step, true);
		}
		for (int i = 0; sweep && i < n; i++) {
			c_carrier(&list[i]);
			service_jobs();
		}
		if (ism) {
			ism_steps();
		}

		int64_t now = k_uptime_get();

		if (any) {
			c_cyc_ms = (uint32_t)(now - c0);
		}
		if (now - mark_ms >= 5000) {
			c_sps = (uint32_t)(((uint64_t)(c_steps - mark_steps) * 1000U +
					    (uint64_t)(now - mark_ms) / 2U) /
					   (uint64_t)(now - mark_ms));
			mark_ms = now;
			mark_steps = c_steps;
		}
		if (!any) {
			k_sleep(K_MSEC(20));
		} else if (now - c0 < CONFIG_APP_CYCLE_MIN_MS) {
			k_sleep(K_MSEC(CONFIG_APP_CYCLE_MIN_MS - (now - c0)));
		}
	}
	return 0;
}
