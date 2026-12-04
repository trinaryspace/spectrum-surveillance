/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * dfsweep (R3/R4, rx_id cell-lo / cell-hi): RF power of cellular downlink
 * carriers and of the 2.4 GHz ISM band on a XIAO ESP32-S3 with esp-sdr, as
 * C and E records (docs/protocol.md) over USB CDC-ACM.
 *
 * One measurement loop on the main thread: an optional continuous survey
 * (E records), the carrier list (C records) and the ISM band (E records, at
 * their own gain). DWELL suspends the loop and captures one frequency back to
 * back (P records: power envelope and occupied bandwidth per capture).
 * Commands arrive on the protocol's reader thread; the ones that touch the
 * radio (SURVEY, GAIN) are queued to the loop and run between two steps. TX
 * (tx.c, CONFIG_APP_TX) also runs between two steps, or ends a DWELL, and
 * transmits in the 2.4 GHz ISM band only.
 */

#include <errno.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include <zephyr/app_version.h>
#include <zephyr/drivers/usb/udc.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/util.h>

#include <esp_sdr/esp_sdr.h>
#include <soc/rtc_cntl_reg.h>

#include "dsp.h"
#include "proto.h"
#include "tx.h"

#define RATE_SURVEY (IS_ENABLED(CONFIG_APP_SURVEY_40MSPS) ? ESP_SDR_RATE_40MSPS : ESP_SDR_RATE_80MSPS)
/* 80 MS/s: a strong AP 20-40 MHz from a capture's centre stays in its unused outer bins instead of
 * aliasing onto the reported +-18 MHz (the analog filter passes +-25.5 MHz). */
#define RATE_ISM    (IS_ENABLED(CONFIG_APP_ISM_40MSPS) ? ESP_SDR_RATE_40MSPS : ESP_SDR_RATE_80MSPS)
#define HALF_SPAN   ((uint32_t)CONFIG_APP_HALF_SPAN_KHZ * 1000U)
#define GUARD       CONFIG_APP_DC_GUARD_BINS
#define BIN_HZ      1000000U
#define HZ_PER_MHZ         1000000LL
/* E records stay below the 255-byte line limit with at most 32 bins (3 x 64 hex digits). */
#define E_MAX_BINS   32
#define MAX_CARRIERS 16
#define ISM_LO_MHZ   2400U
#define ISM_HI_MHZ   2484U /* 2483.5 rounded up to whole bins */
#define MAX_ISM_PIECES 4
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
	/* ISM captures: centre and the [lo, hi) MHz each one reports (ISMPLAN). */
	struct ism_piece {
		uint32_t c, lo, hi;
	} ism_plan[MAX_ISM_PIECES];
	int ism_n;
	bool duty_fixed;
	int duty_dbfs;
	int duty_margin; /* dB above the step's floor, DUTY,auto */
	/* DWELL request (reader thread) and stop flag; the loop runs it. */
	bool dwell_req, dwell_stop;
	uint32_t dwell_mhz, dwell_bw, dwell_s;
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
	.duty_margin = CONFIG_APP_DUTY_MARGIN_DB,
	.ism_plan = {{CONFIG_APP_ISM_CENTRE1_MHZ, ISM_LO_MHZ,
		      (CONFIG_APP_ISM_CENTRE1_MHZ + CONFIG_APP_ISM_CENTRE2_MHZ + 1U) / 2U},
		     {CONFIG_APP_ISM_CENTRE2_MHZ,
		      (CONFIG_APP_ISM_CENTRE1_MHZ + CONFIG_APP_ISM_CENTRE2_MHZ + 1U) / 2U, ISM_HI_MHZ}},
	.ism_n = 2,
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
	c_cyc_ms, c_dwell_cps;
static volatile bool dwell_active;

static volatile bool radio_ok;
static uint32_t cur_mhz;
static int cur_ret = -EAGAIN;

/*
 * Noise floor (dB per 1 MHz bin) per LO position and rate, for the duty
 * threshold: the receiver's response is not flat (about 10 dB between 1.9 and
 * 2.4 GHz), so one floor for the whole scan sat below the noise of the
 * louder steps. Keyed by LO to 10 MHz, so fine SURVEY steps share entries.
 */
#define FLOOR_SLOTS 256
struct floor_slot {
	uint32_t key; /* 0: empty */
	bool valid;
	uint16_t visits;
	float db;
};
#define FLOOR_SETTLE_VISITS 10U
static struct floor_slot floors[FLOOR_SLOTS];
static unsigned int floor_victim;

/* Receive gain of the loop and of the ISM steps (ISM_GAIN_SAME: the loop's). */
#define ISM_GAIN_SAME (-2)
static int main_gain = ESP_SDR_RX_GAIN_AUTO;
static int ism_gain = ISM_GAIN_SAME;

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

static struct floor_slot *floor_slot(uint32_t lo_mhz, enum esp_sdr_rate rate)
{
	uint32_t key = (lo_mhz / 10U) * 8U + (uint32_t)rate + 1U;
	struct floor_slot *empty = NULL;

	for (unsigned int i = 0; i < FLOOR_SLOTS; i++) {
		if (floors[i].key == key) {
			return &floors[i];
		}
		if (floors[i].key == 0U && empty == NULL) {
			empty = &floors[i];
		}
	}
	if (empty == NULL) {
		empty = &floors[floor_victim];
		floor_victim = (floor_victim + 1U) % FLOOR_SLOTS;
	}
	empty->key = key;
	empty->valid = false;
	return empty;
}

static void floor_reset(void)
{
	for (unsigned int i = 0; i < FLOOR_SLOTS; i++) {
		floors[i].valid = false;
	}
}

static float db_to_lin(float db)
{
	return powf(10.0f, db / 10.0f);
}

static float duty_threshold(const struct floor_slot *slot)
{
	bool fixed;
	int dbfs, margin;

	k_mutex_lock(&cfg_lock, K_FOREVER);
	fixed = cfg.duty_fixed;
	dbfs = cfg.duty_dbfs;
	margin = cfg.duty_margin;
	k_mutex_unlock(&cfg_lock);
	if (fixed) {
		return db_to_lin((float)dbfs);
	}
	if (!slot->valid) {
		/* A step's first visit after boot or a gain change has no floor yet: duty 0. */
		return INFINITY;
	}
	return db_to_lin(slot->db + (float)margin);
}

/*
 * Floor tracker: the 25th percentile of a step's bin means, smoothed over the
 * first visits, then rate-limited both ways (see below).
 */
static void floor_update(struct floor_slot *slot, const struct dsp_bins *b)
{
	float v[DSP_MAX_BINS];
	int n = 0;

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

	if (!slot->valid) {
		slot->db = q;
		slot->valid = true;
		slot->visits = 1U;
	} else if (slot->visits < FLOOR_SETTLE_VISITS) {
		slot->db += 0.3f * (q - slot->db); /* settle: the first visits may be off */
		slot->visits++;
	} else {
		/* Down at most 0.5 dB a visit, so one bad capture (e.g. right after a
		 * large retune) cannot pin the floor low; up at most 0.1 dB, so a band
		 * busy end to end does not drag it up quickly. */
		slot->db += CLAMP(q - slot->db, -0.5f, 0.1f);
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
	struct floor_slot *slot = floor_slot(lo_mhz, rate);
	float thr = duty_threshold(slot);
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
		dsp_bins_eval(&bins, thr);
		c_dsp_us = k_cyc_to_us_floor32(k_cycle_get_32() - d0);
	}
	if (bins.segments == 0U) {
		return;
	}
	floor_update(slot, &bins);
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

/* Set the receive gain for the next captures, only when it changes (fixed gains need librftest). */
static void switch_gain(int idx)
{
	if (!IS_ENABLED(CONFIG_ESP_SDR_RFTEST) || idx == esp_sdr_rx_get_gain()) {
		return;
	}
	if (idx >= 0) {
		idx = MIN(idx, esp_sdr_rx_gain_max());
	}
	(void)esp_sdr_rx_set_gain(idx);
}

/*
 * The ISM band at its own gain: a nearby access point drives the ADC to full
 * scale at the gain the cell bands need. Floors are per step, so they stay
 * valid across the switch.
 */
static void ism_steps(void)
{
	struct ism_piece plan[MAX_ISM_PIECES];
	int n;

	k_mutex_lock(&cfg_lock, K_FOREVER);
	n = cfg.ism_n;
	memcpy(plan, cfg.ism_plan, sizeof(plan));
	k_mutex_unlock(&cfg_lock);

	switch_gain(ism_gain == ISM_GAIN_SAME ? main_gain : ism_gain);
	for (int i = 0; i < n; i++) {
		e_step(plan[i].c, RATE_ISM, plan[i].lo, plan[i].hi, 1);
	}
	switch_gain(main_gain);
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
		main_gain = idx;
		/* New gain, new floors. */
		floor_reset();
	}
	return ret;
}

static int apply_ism_gain(int idx)
{
	if (idx >= 0 && !IS_ENABLED(CONFIG_ESP_SDR_RFTEST)) {
		return -ENOTSUP;
	}
	if (idx > esp_sdr_rx_gain_max()) {
		return -EINVAL;
	}
	ism_gain = idx;
	floor_reset();
	return 0;
}

/* ---------------------------------------------------------------- dwell */

#define DWELL_SLICES     CONFIG_APP_DWELL_SLICES
#define DWELL_SAMPLES    (CONFIG_APP_DWELL_SAMPLES / DWELL_SLICES * DWELL_SLICES)
#define DWELL_FFT_SAMPLES (4U * DSP_NFFT)
#define DWELL_MAX_BW_MHZ 40U
#define DWELL_MAX_S      600U

BUILD_ASSERT(CONFIG_APP_DWELL_SAMPLES >= 4 * 256, "APP_DWELL_SAMPLES below one occupancy FFT");
BUILD_ASSERT(CONFIG_APP_DWELL_SAMPLES <= ESP_SDR_SAMPLES_MAX, "APP_DWELL_SAMPLES above one dump bank");
BUILD_ASSERT(DSP_MAX_SEGS >= 4, "occupancy needs 4 FFT segments");

/* Narrowest native rate whose span covers the dwell bandwidth with room for the filter edges. */
static enum esp_sdr_rate dwell_rate(uint32_t bw_mhz)
{
	if (bw_mhz <= 14U && esp_sdr_rx_rate_hz(ESP_SDR_RATE_16MSPS) != 0U) {
		return ESP_SDR_RATE_16MSPS;
	}
	return bw_mhz <= 36U ? ESP_SDR_RATE_40MSPS : ESP_SDR_RATE_80MSPS;
}

static void ack_dwell(uint32_t f, uint32_t bw, uint32_t s, bool on)
{
	rec_t r;

	rec_begin(&r, "ACK");
	rec_str(&r, "DWELL");
	if (on) {
		rec_u32(&r, f);
		rec_u32(&r, bw);
		rec_u32(&r, s);
	} else {
		rec_str(&r, "off");
	}
	rec_end(&r);
}

/* Start offset of the DWELL_FFT_SAMPLES window centred on slice @p s. */
static size_t dwell_window(int s, size_t per)
{
	int64_t c = (int64_t)s * (int64_t)per + (int64_t)per / 2 - (int64_t)DWELL_FFT_SAMPLES / 2;

	return (size_t)CLAMP(c, 0, (int64_t)(DWELL_SAMPLES - DWELL_FFT_SAMPLES));
}

/*
 * One dwell: tune once, narrow the analog filter to the dwell bandwidth, then
 * capture back to back until the time is up or DWELL,off / a new DWELL. Per
 * capture: power of each time slice (all of the filtered band, DC removed),
 * and the 1 MHz bins of [f - bw/2, f + bw/2) above the duty threshold in the
 * loudest slice's neighbourhood (occupied bandwidth). The floor of this LO
 * is learnt from the quietest slice's neighbourhood every few captures.
 */
static void dwell_run(uint32_t f_mhz, uint32_t bw_mhz, uint32_t secs)
{
	enum esp_sdr_rate rate = dwell_rate(bw_mhz);
	uint32_t rate_hz = esp_sdr_rx_rate_hz(rate);
	const size_t per = DWELL_SAMPLES / DWELL_SLICES;
	uint32_t slice_ns = (uint32_t)((uint64_t)per * 1000000000ULL / rate_hz);
	uint32_t cap_us = (uint32_t)((uint64_t)DWELL_SAMPLES * 1000000ULL / rate_hz);
	uint32_t bw_lo, bw_hi;
	struct floor_slot *slot;
	int64_t t_end, mark_ms;
	uint32_t caps = 0, mark_caps = 0;

	if (tune(f_mhz) != 0) {
		proto_err("DWELL", "tune");
		return;
	}
	esp_sdr_rx_bandwidth_range(&bw_lo, &bw_hi);
	(void)esp_sdr_rx_set_bandwidth(CLAMP(bw_mhz + 2U, bw_lo, bw_hi));
	dsp_bins_setup(&bins, (int64_t)f_mhz * HZ_PER_MHZ, rate_hz,
		       (int64_t)f_mhz * HZ_PER_MHZ - (int64_t)bw_mhz * HZ_PER_MHZ / 2, BIN_HZ,
		       (int)bw_mhz, MIN(HALF_SPAN, rate_hz / 2U), GUARD);
	slot = floor_slot(f_mhz, rate);
	dwell_active = true;
	ack_dwell(f_mhz, bw_mhz, secs, true);
	t_end = k_uptime_get() + (int64_t)secs * 1000;
	mark_ms = k_uptime_get();

	for (;;) {
		struct esp_sdr_rx_burst burst;
		struct dsp_burst_stats st;
		uint64_t acc[DWELL_SLICES];
		uint8_t slice_db[DWELL_SLICES];
		int32_t sum_i = 0, sum_q = 0;
		uint32_t clipped = 0;
		int loud = 0, quiet = 0;
		bool stop;
		int64_t now;

		k_mutex_lock(&cfg_lock, K_FOREVER);
		stop = cfg.dwell_stop || cfg.dwell_req;
		cfg.dwell_stop = false;
		k_mutex_unlock(&cfg_lock);
		/* A TX request ends the dwell: the loop serves it next. */
		stop = stop || tx_pending();
		now = k_uptime_get();
		if (stop || now >= t_end) {
			break;
		}
		if (now - mark_ms >= 1000) {
			c_dwell_cps = (uint32_t)(((uint64_t)(caps - mark_caps) * 1000U) /
						 (uint64_t)(now - mark_ms));
			mark_ms = now;
			mark_caps = caps;
		}
		c_caps++;
		if (esp_sdr_rx_capture(rate, DWELL_SAMPLES, &burst) != 0 || burst.count < DWELL_SAMPLES) {
			c_cap_err++;
			continue;
		}
		int64_t t_cap = proto_now_us() - (int64_t)cap_us;
		uint32_t d0 = k_cycle_get_32();

		for (size_t j = 0; j < DWELL_SAMPLES; j++) {
			int32_t i = esp_sdr_rx_i(burst.words[j]), q = esp_sdr_rx_q(burst.words[j]);

			sum_i += i;
			sum_q += q;
			clipped += (i >= 511 || i <= -511 || q >= 511 || q <= -511) ? 1U : 0U;
		}
		int32_t dc_i = sum_i / (int32_t)DWELL_SAMPLES, dc_q = sum_q / (int32_t)DWELL_SAMPLES;

		for (int s = 0; s < DWELL_SLICES; s++) {
			const uint32_t *w = &burst.words[(size_t)s * per];
			uint64_t a = 0;

			for (size_t j = 0; j < per; j++) {
				int32_t i = esp_sdr_rx_i(w[j]) - dc_i, q = esp_sdr_rx_q(w[j]) - dc_q;

				a += (uint64_t)(i * i + q * q);
			}
			acc[s] = a;
			if (a > acc[loud]) {
				loud = s;
			}
			if (a < acc[quiet]) {
				quiet = s;
			}
		}
		for (int s = 0; s < DWELL_SLICES; s++) {
			/* Full scale: a complex tone of amplitude 512 is 0 dBFS, as dsp.h. */
			slice_db[s] = enc_db((float)acc[s] / ((float)per * 512.0f * 512.0f));
		}

		/* Occupied 1 MHz bins around the loudest slice. */
		float thr = duty_threshold(slot);
		uint32_t occ = 0;

		dsp_bins_clear(&bins);
		dsp_burst(&burst.words[dwell_window(loud, per)], DWELL_FFT_SAMPLES, psd, &st, &bins);
		dsp_bins_eval(&bins, thr);
		for (int i = 0; i < bins.n; i++) {
			float p = dsp_bin_mean(&bins, i);

			occ += (p >= 0.0f && p > thr) ? 1U : 0U;
		}
		/* The floor from the quietest slice, the first capture and then every few. */
		if (!slot->valid || caps % CONFIG_APP_DWELL_FLOOR_EVERY == 0U) {
			dsp_bins_clear(&bins);
			dsp_burst(&burst.words[dwell_window(quiet, per)], DWELL_FFT_SAMPLES, psd, &st,
				  &bins);
			dsp_bins_eval(&bins, INFINITY);
			floor_update(slot, &bins);
		}
		c_dsp_us = k_cyc_to_us_floor32(k_cycle_get_32() - d0);

		rec_t r;

		rec_begin_at(&r, "P", t_cap);
		rec_u32(&r, f_mhz * 1000U);
		rec_u32(&r, bw_mhz * 1000U);
		rec_u32(&r, slice_ns);
		rec_hex(&r, slice_db, DWELL_SLICES);
		rec_u32(&r, occ);
		rec_u32(&r, MIN(clipped, 65535U));
		rec_end(&r);
		caps++;
		c_steps++;
	}

	dwell_active = false;
	c_dwell_cps = 0;
	(void)esp_sdr_rx_set_bandwidth(CONFIG_APP_RX_BW_MHZ);
	ack_dwell(0, 0, 0, false);
}

/* Run a requested dwell (and any that replaces it), then return to the loop. */
static void dwell_poll(void)
{
	for (;;) {
		uint32_t f, bw, s;

		k_mutex_lock(&cfg_lock, K_FOREVER);
		if (!cfg.dwell_req) {
			k_mutex_unlock(&cfg_lock);
			return;
		}
		cfg.dwell_req = false;
		cfg.dwell_stop = false;
		f = cfg.dwell_mhz;
		bw = cfg.dwell_bw;
		s = cfg.dwell_s;
		k_mutex_unlock(&cfg_lock);
		dwell_run(f, bw, s);
	}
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

/* Transmit if TX asked for it; the radio is then on another frequency. */
static void tx_service(void)
{
	if (tx_poll()) {
		cur_mhz = 0;
	}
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
			int ret = j.b ? apply_ism_gain(j.a) : apply_gain(j.a);

			if (ret == 0) {
				rec_t r;

				rec_begin(&r, "ACK");
				rec_str(&r, "GAIN");
				if (j.a == ISM_GAIN_SAME) {
					rec_str(&r, "same");
				} else if (j.a < 0) {
					rec_str(&r, "auto");
				} else {
					rec_i32(&r, j.a);
				}
				if (j.b) {
					rec_str(&r, "ism");
				}
				rec_end(&r);
			} else {
				proto_err("GAIN", ret == -ENOTSUP ? "notsup" : "range");
			}
			break;
		}
		}
	}
	tx_service();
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

/*
 * ISMPLAN,<c>:<lo>:<hi>,...  (1 to 4 captures, MHz)  or  ISMPLAN,default.
 * Each capture is centred at c and reports bins [lo, hi); the host puts the
 * strongest access point at the centre of one capture (its IQ image then
 * falls on itself) and keeps the split between captures off its channel.
 */
static void cmd_ismplan(int argc, char **argv)
{
	struct ism_piece tmp[MAX_ISM_PIECES];
	int n = 0;

	if (argc == 2 && strcmp(argv[1], "default") == 0) {
		uint32_t c1 = CONFIG_APP_ISM_CENTRE1_MHZ, c2 = CONFIG_APP_ISM_CENTRE2_MHZ;
		uint32_t split = (c1 + c2 + 1U) / 2U;

		tmp[0] = (struct ism_piece){c1, ISM_LO_MHZ, split};
		tmp[1] = (struct ism_piece){c2, split, ISM_HI_MHZ};
		n = 2;
	} else {
		uint32_t half = CONFIG_APP_HALF_SPAN_KHZ / 1000U;

		if (argc < 2 || argc - 1 > MAX_ISM_PIECES) {
			proto_err("ISMPLAN", "args");
			return;
		}
		for (int i = 1; i < argc; i++) {
			char *p = argv[i], *end;
			unsigned long c = strtoul(p, &end, 10), lo, hi;

			if (*end != ':') {
				proto_err("ISMPLAN", "args");
				return;
			}
			lo = strtoul(end + 1, &end, 10);
			if (*end != ':') {
				proto_err("ISMPLAN", "args");
				return;
			}
			hi = strtoul(end + 1, &end, 10);
			/* Inside the band, at least 1 MHz, and within the capture's usable span. */
			if (*end != 0 || lo < ISM_LO_MHZ || hi > ISM_HI_MHZ || hi <= lo ||
			    lo + half < c || hi > c + half) {
				proto_err("ISMPLAN", "range");
				return;
			}
			tmp[n++] = (struct ism_piece){(uint32_t)c, (uint32_t)lo, (uint32_t)hi};
		}
	}
	k_mutex_lock(&cfg_lock, K_FOREVER);
	memcpy(cfg.ism_plan, tmp, (size_t)n * sizeof(tmp[0]));
	cfg.ism_n = n;
	k_mutex_unlock(&cfg_lock);
	proto_ack(argc, argv);
}

static void cmd_gain(int argc, char **argv)
{
	struct job j = {.type = JOB_GAIN};
	uint32_t idx;

	/* GAIN,<n|auto>   GAIN,<n|auto|same>,ism (the ISM steps' own gain; same = the loop's). */
	j.b = argc == 3 && strcmp(argv[2], "ism") == 0;
	if (argc != 2 && !j.b) {
		proto_err("GAIN", "args");
		return;
	}
	if (strcmp(argv[1], "auto") == 0) {
		j.a = ESP_SDR_RX_GAIN_AUTO;
	} else if (j.b && strcmp(argv[1], "same") == 0) {
		j.a = ISM_GAIN_SAME;
	} else if (parse_u32(argv[1], &idx) && idx <= 127U) {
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

/* DUTY,auto[,<margin dB>]: tracked floor + margin.  DUTY,<dBFS>: fixed threshold per 1 MHz bin, e.g. -70. */
static void cmd_duty(int argc, char **argv)
{
	char *end;
	long v;

	if ((argc == 2 || argc == 3) && strcmp(argv[1], "auto") == 0) {
		int margin = -1;

		if (argc == 3) {
			v = strtol(argv[2], &end, 10);
			if (argv[2][0] == '\0' || *end != '\0' || v < 1 || v > 40) {
				proto_err("DUTY", "margin");
				return;
			}
			margin = (int)v;
		}
		k_mutex_lock(&cfg_lock, K_FOREVER);
		cfg.duty_fixed = false;
		if (margin > 0) {
			cfg.duty_margin = margin;
		}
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
 * DWELL,<f_mhz>,<bw_mhz>[,<seconds>]: suspend the loop and capture f back to
 * back (P records). The loop ACKs when it starts and sends ACK,DWELL,off when
 * it ends. DWELL,off ends it early. A new DWELL replaces a running one.
 */
static void cmd_dwell(int argc, char **argv)
{
	uint32_t f, bw, s = CONFIG_APP_DWELL_DEFAULT_S;

	if (argc == 2 && strcmp(argv[1], "off") == 0) {
		bool active;

		k_mutex_lock(&cfg_lock, K_FOREVER);
		cfg.dwell_req = false;
		active = dwell_active;
		cfg.dwell_stop = active;
		k_mutex_unlock(&cfg_lock);
		if (!active) {
			proto_ack(argc, argv);
		}
		return;
	}
	if (argc < 3 || argc > 4 || !parse_u32(argv[1], &f) || !parse_u32(argv[2], &bw) ||
	    (argc == 4 && !parse_u32(argv[3], &s)) || f < ESP_SDR_FREQ_MIN_MHZ ||
	    f > ESP_SDR_FREQ_MAX_MHZ || bw < 1U || bw > DWELL_MAX_BW_MHZ || s < 1U ||
	    s > DWELL_MAX_S) {
		proto_err("DWELL", "args");
		return;
	}
	if (!radio_ok) {
		proto_err("DWELL", "noradio");
		return;
	}
	k_mutex_lock(&cfg_lock, K_FOREVER);
	cfg.dwell_mhz = f;
	cfg.dwell_bw = bw;
	cfg.dwell_s = s;
	cfg.dwell_req = true;
	cfg.dwell_stop = dwell_active;
	k_mutex_unlock(&cfg_lock);
}

/*
 * USJ: hand the USB PHY to the USB-Serial-JTAG (as apps/common's "usj"
 * shell command), so esptool can reset and flash without the BOOT button.
 * The next boot of this image takes the port back.
 *
 * The device leaves the bus first (soft disconnect) and stays off it for
 * 200 ms. Without that, a host behind a hub (the Pi) never sees it go: it
 * keeps talking to the CDC-ACM port, which then stalls every request, and
 * never enumerates the USB-Serial-JTAG.
 */
static void usj_handler(struct k_work *work)
{
	ARG_UNUSED(work);
	(void)udc_disable(DEVICE_DT_GET(DT_NODELABEL(zephyr_udc0)));
	k_msleep(200);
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
	main_gain = esp_sdr_rx_get_gain();
	ism_gain = (CONFIG_APP_ISM_GAIN >= 0 && IS_ENABLED(CONFIG_ESP_SDR_RFTEST))
			   ? MIN(CONFIG_APP_ISM_GAIN, esp_sdr_rx_gain_max())
			   : ISM_GAIN_SAME;
	printk("dfsweep: radio ready, gain %d, ISM gain %d (max %d)\n", main_gain, ism_gain,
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
	proto_register_cmd("ISMPLAN", cmd_ismplan);
	proto_register_cmd("GAIN", cmd_gain);
	proto_register_cmd("ROLE", cmd_role);
	proto_register_cmd("DUTY", cmd_duty);
	proto_register_cmd("USJ", cmd_usj);
	proto_register_cmd("DWELL", cmd_dwell);
	proto_register_counter("steps", &c_steps);
	proto_register_counter("sps", &c_sps);
	proto_register_counter("caps", &c_caps);
	proto_register_counter("tune_err", &c_tune_err);
	proto_register_counter("cap_err", &c_cap_err);
	proto_register_counter("tune_us", &c_tune_us);
	proto_register_counter("dsp_us", &c_dsp_us);
	proto_register_counter("cyc_ms", &c_cyc_ms);
	proto_register_counter("dwell_cps", &c_dwell_cps);
	tx_init();
	proto_init("cell-hi");

	radio_ok = radio_init();
	tx_set_radio(radio_ok);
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
		dwell_poll();
		tx_service();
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
