/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Band-locked transmit, see tx.h and README.md ("Transmit").
 *
 * The reader thread checks a request and queues it; the loop thread
 * synthesises the waveform into dump bank 0 and loops it through the TX DAC
 * (esp_sdr_tx_loop_*: gapless, one period of up to ESP_SDR_SAMPLES_MAX
 * samples replayed back to back) until the time is up, TX,off or a new TX.
 * The front end is back in RX when it returns.
 *
 * Band lock: the DAC runs at 80 MS/s around an LO on a whole MHz. A baseband
 * component at +f also leaves an IQ image at -f and the LO leaks through, so
 * every |f| the waveform holds must satisfy LO +- |f| inside
 * [2400 MHz + guard, 2483.5 MHz - guard], and |f| stays below
 * CONFIG_APP_TX_MAX_OFFSET_KHZ so the DAC's images at f +- 80 MHz land far
 * outside the band and in the analog filter's stop band. tone, chirp and
 * noise are checked from their parameters; an uploaded waveform from its FFT
 * (power beyond the limit at most CONFIG_APP_TX_OOB_DBC below the total).
 */

#include "tx.h"

#include <errno.h>
#include <math.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>

#include <zephyr/kernel.h>
#include <zephyr/sys/util.h>

#include <esp_sdr/esp_sdr.h>
#include <esp_sdr/esp_sdr_tx.h>

#include "proto.h"

#define TX_RATE  ESP_SDR_RATE_80MSPS
#define FS_HZ    80000000
#define TWO_PI_F 6.28318530717958647692f
#define TWO_PI_D 6.28318530717958647692

#define ISM_LO_KHZ 2400000
#define ISM_HI_KHZ 2483500

/* tone: one period of 16000 samples (200 us), so offsets fall on a 5 kHz grid. */
#define TONE_N 16000U
/* noise and the uploaded waveform's check: one radix-2 FFT of up to FFT_N points. */
#define FFT_N  4096U
/* The FFT works on floats in the bank after the first FFT_N words (the waveform). */
#define SCRATCH_WORDS (FFT_N + 2U * FFT_N)
#define CUSTOM_MAX    CONFIG_APP_TX_CUSTOM_MAX
/* Samples per TXW line: 5 hex digits each; "TXW,4095," + 23 x 5 + newline fits 127 bytes. */
#define TXW_MAX       23U

BUILD_ASSERT(IS_POWER_OF_TWO(CUSTOM_MAX) && CUSTOM_MAX >= ESP_SDR_SAMPLES_MIN && CUSTOM_MAX <= FFT_N,
	     "APP_TX_CUSTOM_MAX must be a power of two, 256 to 4096");
BUILD_ASSERT(TONE_N <= ESP_SDR_SAMPLES_MAX, "tone period above one dump bank");

enum tx_mode {
	TX_TONE,
	TX_CHIRP,
	TX_NOISE,
	TX_CUSTOM,
};

static const char *const mode_names[] = {"tone", "chirp", "noise", "custom"};

struct tx_req {
	enum tx_mode mode;
	uint32_t lo_mhz;
	uint32_t n;     /* samples per period */
	uint32_t ms;
	int power;
	int32_t fmax;   /* largest allowed |baseband offset|, Hz */
	int32_t off;    /* tone: offset, Hz (on the TONE_N grid) */
	int32_t f0;     /* chirp: start offset, Hz */
	double f1;      /* chirp: end offset, Hz (moved so a period holds whole cycles) */
	uint32_t half;  /* noise: tones each side of the LO */
};

static K_MUTEX_DEFINE(tx_lock);
static struct tx_req pending_req;
static bool req_pending, stop_req;
static volatile bool active;
static volatile bool radio;

/* Uploaded waveform (TXW), raw DAC words as esp_sdr_tx_word(). */
static uint32_t custom[CUSTOM_MAX];

/* ---------------------------------------------------------------- helpers */

static bool parse_u32(const char *s, uint32_t *out)
{
	char *end;
	unsigned long v;

	if (s == NULL || *s == '\0' || *s == '-') {
		return false;
	}
	v = strtoul(s, &end, 10);
	if (*end != '\0' || v > UINT32_MAX) {
		return false;
	}
	*out = (uint32_t)v;
	return true;
}

static bool parse_i32(const char *s, int32_t *out)
{
	char *end;
	long v;

	if (s == NULL || *s == '\0') {
		return false;
	}
	v = strtol(s, &end, 10);
	if (*end != '\0' || v < INT32_MIN || v > INT32_MAX) {
		return false;
	}
	*out = (int32_t)v;
	return true;
}

/* Largest |baseband offset| in Hz whose signal and IQ image stay in band at @p lo_mhz, -1 if none. */
static int32_t band_fmax_hz(uint32_t lo_mhz)
{
	int64_t lo_khz = (int64_t)lo_mhz * 1000;
	int64_t room = MIN(lo_khz - ISM_LO_KHZ, ISM_HI_KHZ - lo_khz) - CONFIG_APP_TX_GUARD_KHZ;

	room = MIN(room, (int64_t)CONFIG_APP_TX_MAX_OFFSET_KHZ);
	return room < 0 ? -1 : (int32_t)(room * 1000);
}

static int16_t q10(float v)
{
	int x = (int)(v + (v < 0.0f ? -0.5f : 0.5f));

	return (int16_t)CLAMP(x, -511, 511);
}

/* Sign-extended I and Q of a raw DAC word. */
static int dac_i(uint32_t w)
{
	return (int)((w & 0x3ffU) ^ 0x200U) - 0x200;
}

static int dac_q(uint32_t w)
{
	return (int)(((w >> 10) & 0x3ffU) ^ 0x200U) - 0x200;
}

/* In-place radix-2 FFT of @p n interleaved complex floats; @p sign -1 forward, +1 inverse (unscaled). */
static void fft(float *x, unsigned int n, int sign)
{
	for (unsigned int i = 1, j = 0; i < n; i++) {
		unsigned int bit = n >> 1;

		for (; (j & bit) != 0U; bit >>= 1) {
			j ^= bit;
		}
		j ^= bit;
		if (i < j) {
			float t = x[2 * i];

			x[2 * i] = x[2 * j];
			x[2 * j] = t;
			t = x[2 * i + 1];
			x[2 * i + 1] = x[2 * j + 1];
			x[2 * j + 1] = t;
		}
	}
	for (unsigned int len = 2; len <= n; len <<= 1) {
		unsigned int h = len / 2;

		for (unsigned int k = 0; k < h; k++) {
			/* Twiddles straight from cos/sin: no drift over the 2048-step stages. */
			float a = (float)sign * TWO_PI_F * (float)k / (float)len;
			float wr = cosf(a), wi = sinf(a);

			for (unsigned int i = k; i < n; i += len) {
				float *p = &x[2 * i], *q = &x[2 * (i + h)];
				float tr = q[0] * wr - q[1] * wi, ti = q[0] * wi + q[1] * wr;

				q[0] = p[0] - tr;
				q[1] = p[1] - ti;
				p[0] += tr;
				p[1] += ti;
			}
		}
	}
}

static uint32_t rng_state;

static uint32_t rng_next(void)
{
	uint32_t x = rng_state;

	x ^= x << 13;
	x ^= x >> 17;
	x ^= x << 5;
	rng_state = x;
	return x;
}

/* ---------------------------------------------------------------- synthesis (loop thread) */

static void tone_fill(uint32_t *w, const struct tx_req *q)
{
	/* Whole cycles per period: the loop wraps without a phase step. */
	int32_t cycles = q->off / (FS_HZ / (int32_t)TONE_N);
	uint32_t m = (uint32_t)(cycles < 0 ? cycles + (int32_t)TONE_N : cycles);

	for (uint32_t j = 0; j < TONE_N; j++) {
		float a = TWO_PI_F * (float)((m * j) % TONE_N) / (float)TONE_N;

		w[j] = esp_sdr_tx_word(q10((float)CONFIG_APP_TX_AMP * cosf(a)),
				       q10((float)CONFIG_APP_TX_AMP * sinf(a)));
	}
}

/*
 * Triangle chirp: f0 to f1 over the first half period, back to f0 over the
 * second. No frequency jump at the wrap, so the spectrum ends within about
 * sqrt(2B/T) + 2/T of [f0, f1] (-40 dBc); a sawtooth's jump spreads it 10x
 * further. Phase in cycles, t from 0 to T: f0 t + (f1 - f0) t^2 / T up to T/2,
 * then mirrored; f1 is chosen so it ends on a whole cycle at T.
 */
static void chirp_fill(uint32_t *w, const struct tx_req *q)
{
	double T = (double)q->n / (double)FS_HZ, d = q->f1 - (double)q->f0;
	double c_half = T * ((double)q->f0 + q->f1) / 4.0;

	for (uint32_t j = 0; j < q->n; j++) {
		double t = (double)j / (double)FS_HZ, c;

		if (j < q->n / 2U) {
			c = (double)q->f0 * t + d * t * t / T;
		} else {
			double u = t - T / 2.0;

			c = c_half + q->f1 * u - d * u * u / T;
		}
		float a = TWO_PI_F * (float)(c - floor(c));

		w[j] = esp_sdr_tx_word(q10((float)CONFIG_APP_TX_AMP * cosf(a)),
				       q10((float)CONFIG_APP_TX_AMP * sinf(a)));
	}
}

/* Equal tones at random phases on the FFT_N grid (19.53 kHz), |f| <= half bins, no DC. */
static void noise_fill(uint32_t *w, float *x, const struct tx_req *q)
{
	float peak = 0.0f, scale;

	memset(x, 0, 2U * FFT_N * sizeof(float));
	rng_state = k_cycle_get_32() | 1U;
	for (uint32_t k = 1; k <= q->half; k++) {
		for (int side = 0; side < 2; side++) {
			uint32_t b = side ? FFT_N - k : k;
			float a = TWO_PI_F * (float)(rng_next() >> 8) / 16777216.0f;

			x[2 * b] = cosf(a);
			x[2 * b + 1] = sinf(a);
		}
	}
	fft(x, FFT_N, +1);
	for (uint32_t j = 0; j < 2U * FFT_N; j++) {
		peak = MAX(peak, fabsf(x[j]));
	}
	scale = peak > 0.0f ? (float)CONFIG_APP_TX_AMP / peak : 0.0f;
	for (uint32_t j = 0; j < FFT_N; j++) {
		w[j] = esp_sdr_tx_word(q10(x[2 * j] * scale), q10(x[2 * j + 1] * scale));
	}
}

/*
 * Copy the uploaded waveform to the bank and measure the share of its power
 * beyond the allowed offset, in tenths of a dB (-999: none).
 * @retval -ENODATA if the waveform is all zero.
 */
static int custom_fill(uint32_t *w, float *x, const struct tx_req *q, int32_t *oob_tenths)
{
	double total = 0.0, oob = 0.0;
	uint32_t n = q->n;

	k_mutex_lock(&tx_lock, K_FOREVER);
	memcpy(w, custom, n * sizeof(uint32_t));
	k_mutex_unlock(&tx_lock);

	for (uint32_t j = 0; j < n; j++) {
		x[2 * j] = (float)dac_i(w[j]);
		x[2 * j + 1] = (float)dac_q(w[j]);
	}
	fft(x, n, -1);
	for (uint32_t k = 0; k < n; k++) {
		int32_t s = k < n / 2U ? (int32_t)k : (int32_t)k - (int32_t)n;
		double f = fabs((double)s * (double)FS_HZ / (double)n);
		double p = (double)x[2 * k] * (double)x[2 * k] + (double)x[2 * k + 1] * (double)x[2 * k + 1];

		total += p;
		/* Nyquist bin: +-40 MHz, always beyond the limit. */
		if (f > (double)q->fmax || k == n / 2U) {
			oob += p;
		}
	}
	if (total <= 0.0) {
		return -ENODATA;
	}
	*oob_tenths = oob > 0.0 ? (int32_t)lround(100.0 * log10(oob / total)) : -999;
	*oob_tenths = MAX(*oob_tenths, -999);
	return 0;
}

/* ---------------------------------------------------------------- run (loop thread) */

static void ack_start(const struct tx_req *q, int32_t oob_tenths)
{
	rec_t r;

	rec_begin(&r, "ACK");
	rec_str(&r, "TX");
	rec_str(&r, mode_names[q->mode]);
	rec_u32(&r, q->lo_mhz);
	switch (q->mode) {
	case TX_TONE:
		rec_i32(&r, q->off);
		break;
	case TX_CHIRP:
		rec_i32(&r, q->f0);
		rec_i32(&r, (int32_t)lround(q->f1));
		break;
	case TX_NOISE:
		rec_u32(&r, (uint32_t)lround(2.0 * q->half * (double)FS_HZ / FFT_N));
		break;
	case TX_CUSTOM:
		rec_fixed1(&r, oob_tenths);
		break;
	}
	rec_u32(&r, q->n);
	rec_u32(&r, q->ms);
	rec_i32(&r, q->power);
	rec_end(&r);
}

static void ack_off(uint32_t elapsed_ms)
{
	rec_t r;

	rec_begin(&r, "ACK");
	rec_str(&r, "TX");
	rec_str(&r, "off");
	rec_u32(&r, elapsed_ms);
	rec_end(&r);
}

static void tx_run(const struct tx_req *q)
{
	size_t bank_words;
	uint32_t *w = esp_sdr_tx_loop_buf(0, &bank_words);
	float *x;
	int32_t oob_tenths = 0;
	int64_t t0, t_end;
	int ret;

	if (w == NULL || bank_words < SCRATCH_WORDS) {
		proto_err("TX", "bank");
		return;
	}
	x = (float *)&w[FFT_N];
	if (esp_sdr_set_freq(q->lo_mhz) != 0) {
		proto_err("TX", "tune");
		return;
	}
	/* The bank belongs to the CPUs between captures: synthesise in place. */
	switch (q->mode) {
	case TX_TONE:
		tone_fill(w, q);
		break;
	case TX_CHIRP:
		chirp_fill(w, q);
		break;
	case TX_NOISE:
		noise_fill(w, x, q);
		break;
	case TX_CUSTOM:
		if (custom_fill(w, x, q, &oob_tenths) != 0) {
			proto_err("TX", "empty");
			return;
		}
		if (oob_tenths > -10 * CONFIG_APP_TX_OOB_DBC) {
			char why[24];

			/* ERR,TX,oob=<dB>: how far the waveform is from the band lock (one reason field). */
			snprintf(why, sizeof(why), "oob=%s%d.%d", oob_tenths < 0 ? "-" : "",
				 abs(oob_tenths) / 10, abs(oob_tenths) % 10);
			proto_err("TX", why);
			return;
		}
		break;
	}

	ret = esp_sdr_tx_set_gain(q->power);
	if (ret != 0) {
		proto_err("TX", ret == -ENOTSUP ? "notsup" : "power");
		return;
	}
	ret = esp_sdr_tx_loop_begin(TX_RATE);
	if (ret != 0) {
		proto_err("TX", "begin");
		return;
	}
	ret = esp_sdr_tx_loop_start(0, q->n);
	if (ret != 0) {
		esp_sdr_tx_loop_end();
		proto_err("TX", "start");
		return;
	}
	active = true;
	ack_start(q, oob_tenths);
	t0 = k_uptime_get();
	t_end = t0 + q->ms;

	while (k_uptime_get() < t_end) {
		bool stop;

		k_mutex_lock(&tx_lock, K_FOREVER);
		stop = stop_req || req_pending;
		stop_req = false;
		k_mutex_unlock(&tx_lock);
		if (stop) {
			break;
		}
		k_sleep(K_MSEC(5));
	}

	esp_sdr_tx_loop_end(); /* back to RX */
	active = false;
	ack_off((uint32_t)(k_uptime_get() - t0));
}

bool tx_poll(void)
{
	bool used = false;

	for (;;) {
		struct tx_req q;

		k_mutex_lock(&tx_lock, K_FOREVER);
		if (!req_pending) {
			k_mutex_unlock(&tx_lock);
			return used;
		}
		q = pending_req;
		req_pending = false;
		stop_req = false;
		k_mutex_unlock(&tx_lock);
		tx_run(&q);
		used = true;
	}
}

bool tx_pending(void)
{
	bool p;

	k_mutex_lock(&tx_lock, K_FOREVER);
	p = req_pending;
	k_mutex_unlock(&tx_lock);
	return p;
}

void tx_set_radio(bool ok)
{
	radio = ok;
}

/* ---------------------------------------------------------------- commands (reader thread) */

/* Check the request's parameters and band; @return the ERR reason, NULL if it may go. */
static const char *tx_check(int argc, char **argv, struct tx_req *q)
{
	uint32_t power = 0, n_args, u;
	int32_t a, b;

	if (strcmp(argv[1], "tone") == 0) {
		q->mode = TX_TONE;
		n_args = 5;
	} else if (strcmp(argv[1], "chirp") == 0) {
		q->mode = TX_CHIRP;
		n_args = 7;
	} else if (strcmp(argv[1], "noise") == 0) {
		q->mode = TX_NOISE;
		n_args = 5;
	} else if (strcmp(argv[1], "custom") == 0) {
		q->mode = TX_CUSTOM;
		n_args = 5;
	} else {
		return "args";
	}
	if ((uint32_t)argc != n_args && (uint32_t)argc != n_args + 1U) {
		return "args";
	}
	if (!parse_u32(argv[2], &q->lo_mhz) || !parse_u32(argv[n_args - 1U], &q->ms) ||
	    ((uint32_t)argc == n_args + 1U && !parse_u32(argv[n_args], &power))) {
		return "args";
	}
	if (q->ms < 1U || q->ms > CONFIG_APP_TX_MAX_MS ||
	    power > (uint32_t)MIN(CONFIG_APP_TX_POWER_MAX, esp_sdr_tx_gain_max())) {
		return "range";
	}
	q->power = (int)power;
	q->fmax = q->lo_mhz >= ISM_LO_KHZ / 1000 && q->lo_mhz <= ISM_HI_KHZ / 1000
			  ? band_fmax_hz(q->lo_mhz)
			  : -1;
	if (q->fmax < 0) {
		return "band";
	}

	switch (q->mode) {
	case TX_TONE: /* TX,tone,<lo>,<off_khz>,<ms>[,<p>] */
		if (!parse_i32(argv[3], &a) || a <= -FS_HZ / 2000 || a >= FS_HZ / 2000) {
			return "args";
		}
		q->n = TONE_N;
		/* Onto the 5 kHz grid of one TONE_N period. */
		q->off = (int32_t)lround((double)a * 1000.0 / (FS_HZ / TONE_N)) * (FS_HZ / (int32_t)TONE_N);
		if (abs(q->off) > q->fmax) {
			return "band";
		}
		break;
	case TX_CHIRP: { /* TX,chirp,<lo>,<f0_khz>,<f1_khz>,<period_us>,<ms>[,<p>] */
		double avg;

		if (!parse_i32(argv[3], &a) || !parse_i32(argv[4], &b) || !parse_u32(argv[5], &u) ||
		    abs(a) >= FS_HZ / 2000 || abs(b) >= FS_HZ / 2000 || u > ESP_SDR_SAMPLES_MAX) {
			return "args";
		}
		q->n = u * (FS_HZ / 1000000);
		if (q->n < ESP_SDR_SAMPLES_MIN || q->n > ESP_SDR_SAMPLES_MAX) {
			return "range";
		}
		q->f0 = a * 1000;
		/* Whole cycles per period (mean frequency on the FS/n grid): no phase step at the wrap. */
		avg = round((double)q->n * ((double)a + (double)b) * 1000.0 / (2.0 * FS_HZ));
		q->f1 = 2.0 * FS_HZ * avg / (double)q->n - (double)q->f0;
		/* Beyond its ends the triangle's spectrum falls below -40 dBc within this (see chirp_fill()). */
		double T = (double)q->n / FS_HZ;
		double spill = sqrt(2.0 * fabs(q->f1 - (double)q->f0) / T) + 2.0 / T;

		if (MAX(fabs((double)q->f0), fabs(q->f1)) + spill > (double)q->fmax) {
			return "band";
		}
		break;
	}
	case TX_NOISE: /* TX,noise,<lo>,<bw_khz>,<ms>[,<p>] */
		if (!parse_u32(argv[3], &u) || u > FS_HZ / 1000) {
			return "args";
		}
		q->n = FFT_N;
		q->half = (uint32_t)((double)u * 500.0 / ((double)FS_HZ / FFT_N));
		if (q->half < 1U) {
			return "range";
		}
		if ((double)(q->half + 1U) * FS_HZ / FFT_N > (double)q->fmax) {
			return "band";
		}
		break;
	case TX_CUSTOM: /* TX,custom,<lo>,<n>,<ms>[,<p>] */
		if (!parse_u32(argv[3], &q->n)) {
			return "args";
		}
		if (!IS_POWER_OF_TWO(q->n) || q->n < ESP_SDR_SAMPLES_MIN || q->n > CUSTOM_MAX) {
			return "range";
		}
		break;
	}
	return NULL;
}

/*
 * TX,<mode>,...: start transmitting (the loop ACKs when it starts and sends
 * ACK,TX,off when it ends). TX,off ends it early. A new TX replaces a running one.
 */
static void cmd_tx(int argc, char **argv)
{
	struct tx_req q = {0};
	const char *why;

	if (argc == 2 && strcmp(argv[1], "off") == 0) {
		bool was;

		k_mutex_lock(&tx_lock, K_FOREVER);
		req_pending = false;
		was = active;
		stop_req = was;
		k_mutex_unlock(&tx_lock);
		if (!was) {
			ack_off(0);
		}
		return;
	}
	if (argc < 2) {
		proto_err("TX", "args");
		return;
	}
	why = tx_check(argc, argv, &q);
	if (why != NULL) {
		proto_err("TX", why);
		return;
	}
	if (!radio) {
		proto_err("TX", "noradio");
		return;
	}
	k_mutex_lock(&tx_lock, K_FOREVER);
	pending_req = q;
	req_pending = true;
	stop_req = active;
	k_mutex_unlock(&tx_lock);
}

static int hexval(char c)
{
	if (c >= '0' && c <= '9') {
		return c - '0';
	}
	if (c >= 'a' && c <= 'f') {
		return c - 'a' + 10;
	}
	if (c >= 'A' && c <= 'F') {
		return c - 'A' + 10;
	}
	return -1;
}

/* TXW,<index>,<hex>: samples from index on, 5 hex digits each (raw DAC word: Q << 10 | I). */
static void cmd_txw(int argc, char **argv)
{
	uint32_t idx, tmp[TXW_MAX];
	size_t len, cnt;
	rec_t r;

	if (argc != 3 || !parse_u32(argv[1], &idx)) {
		proto_err("TXW", "args");
		return;
	}
	len = strlen(argv[2]);
	cnt = len / 5U;
	if (len == 0U || len % 5U != 0U || cnt > TXW_MAX) {
		proto_err("TXW", "args");
		return;
	}
	if (idx > CUSTOM_MAX || cnt > CUSTOM_MAX - idx) {
		proto_err("TXW", "range");
		return;
	}
	for (size_t s = 0; s < cnt; s++) {
		uint32_t v = 0;

		for (size_t d = 0; d < 5U; d++) {
			int h = hexval(argv[2][s * 5U + d]);

			if (h < 0) {
				proto_err("TXW", "args");
				return;
			}
			v = (v << 4) | (uint32_t)h;
		}
		tmp[s] = v;
	}
	k_mutex_lock(&tx_lock, K_FOREVER);
	memcpy(&custom[idx], tmp, cnt * sizeof(uint32_t));
	k_mutex_unlock(&tx_lock);

	rec_begin(&r, "ACK");
	rec_str(&r, "TXW");
	rec_u32(&r, idx);
	rec_u32(&r, (uint32_t)cnt);
	rec_end(&r);
}

void tx_init(void)
{
	proto_register_cmd("TX", cmd_tx);
	proto_register_cmd("TXW", cmd_txw);
}
