/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Welch spectrum as esp-sdr-zephyr/apps/capture computes it (Hann window,
 * 256-point segments without overlap, per-bin power normalized so the bins
 * sum to the mean power), with the twiddles and bit reversal precomputed and
 * the FFT in IRAM: about 150 us per segment on the S3 at 240 MHz
 * (doc/hardware-quirks.md measured 150.6 us for the same radix-2 in C).
 */

#include "dsp.h"

#include <math.h>
#include <stdlib.h>
#include <string.h>

#include <zephyr/kernel.h>
#include <zephyr/sys/util.h>

#include <esp_attr.h>

#define TWO_PI    6.28318530718f
#define FULLSCALE 512.0f
#define FLOOR_DB  (-150.0f)
/* Raw words: I in bits 19:10, Q in bits 9:0, signed 10-bit (esp_sdr_rx_i/q). */
#define WORD_I(w) ((float)((int32_t)((w) << 12) >> 22))
#define WORD_Q(w) ((float)((int32_t)((w) << 22) >> 22))

static float re[DSP_NFFT], im[DSP_NFFT];
/* Hann window over the full scale. */
static float win[DSP_NFFT];
static float tw_c[DSP_NFFT / 2], tw_s[DSP_NFFT / 2];
static uint8_t bitrev[DSP_NFFT];
/* 1 / (NFFT * sum(w^2)): one segment's bins then sum to its mean power. */
static float inv_wgain;

void dsp_init(void)
{
	float wsum = 0.0f;
	unsigned int bits = 0;

	while ((1U << bits) < DSP_NFFT) {
		bits++;
	}
	for (unsigned int k = 0; k < DSP_NFFT; k++) {
		float h = 0.5f - 0.5f * cosf(TWO_PI * (float)k / (float)DSP_NFFT);
		unsigned int r = 0;

		wsum += h * h;
		win[k] = h / FULLSCALE;
		for (unsigned int b = 0; b < bits; b++) {
			r |= ((k >> b) & 1U) << (bits - 1U - b);
		}
		bitrev[k] = (uint8_t)r;
	}
	inv_wgain = 1.0f / ((float)DSP_NFFT * wsum);
	for (unsigned int k = 0; k < DSP_NFFT / 2; k++) {
		tw_c[k] = cosf(-TWO_PI * (float)k / (float)DSP_NFFT);
		tw_s[k] = sinf(-TWO_PI * (float)k / (float)DSP_NFFT);
	}
}

/* In-place radix-2 DIT on re/im, input already in bit-reversed order. */
static IRAM_ATTR __attribute__((noinline)) void fft(void)
{
	for (unsigned int len = 2, step = DSP_NFFT / 2; len <= DSP_NFFT; len <<= 1, step >>= 1) {
		unsigned int half = len / 2;

		for (unsigned int i = 0; i < DSP_NFFT; i += len) {
			for (unsigned int k = 0; k < half; k++) {
				float wr = tw_c[k * step], wi = tw_s[k * step];
				unsigned int a = i + k, b = a + half;
				float tr = re[b] * wr - im[b] * wi;
				float ti = re[b] * wi + im[b] * wr;

				re[b] = re[a] - tr;
				im[b] = im[a] - ti;
				re[a] += tr;
				im[a] += ti;
			}
		}
	}
}

/* Whether FFT bin k is used: not at the LO, not beyond the usable span. */
static bool bin_used(unsigned int k, uint32_t df, uint32_t half_span_hz, unsigned int guard)
{
	int s = k < DSP_NFFT / 2 ? (int)k : (int)k - DSP_NFFT;
	unsigned int a = (unsigned int)abs(s);

	return a > guard && (uint64_t)a * df + df / 2U <= half_span_hz;
}

static int64_t floor_div(int64_t a, int64_t b)
{
	int64_t q = a / b;

	return (a % b != 0 && (a < 0) != (b < 0)) ? q - 1 : q;
}

void dsp_bins_setup(struct dsp_bins *b, int64_t lo_hz, uint32_t rate_hz, int64_t f0_hz,
		    uint32_t bin_hz, int n, uint32_t half_span_hz, unsigned int guard)
{
	uint32_t df = rate_hz / DSP_NFFT;

	n = CLAMP(n, 0, DSP_MAX_BINS);
	b->n = n;
	b->segments = 0;
	for (int i = 0; i < n; i++) {
		b->cov[i] = 0.0f;
		b->sum[i] = 0.0f;
		b->peak[i] = 0.0f;
		b->above[i] = 0;
	}
	for (unsigned int k = 0; k < DSP_NFFT; k++) {
		int s = k < DSP_NFFT / 2 ? (int)k : (int)k - DSP_NFFT;
		int64_t lo = lo_hz + (int64_t)s * df - df / 2;
		int64_t hi = lo + df;
		int64_t b0 = floor_div(lo - f0_hz, bin_hz);

		b->ob[k][0] = b->ob[k][1] = -1;
		b->w[k][0] = b->w[k][1] = 0.0f;
		if (!bin_used(k, df, half_span_hz, guard)) {
			continue;
		}
		for (int j = 0; j < 2; j++) {
			int64_t ob = b0 + j;
			int64_t blo = f0_hz + ob * bin_hz, bhi = blo + bin_hz;
			int64_t ov = MIN(hi, bhi) - MAX(lo, blo);

			if (ob < 0 || ob >= n || ov <= 0) {
				continue;
			}
			b->ob[k][j] = (int8_t)ob;
			b->w[k][j] = (float)ov / (float)df;
			b->cov[ob] += (float)ov / (float)bin_hz;
		}
	}
}

void dsp_burst(const uint32_t *words, size_t count, float *psd, struct dsp_burst_stats *st,
	       struct dsp_bins *b)
{
	unsigned int segments = MIN(count / DSP_NFFT, DSP_MAX_SEGS);
	int32_t sum_i = 0, sum_q = 0;
	uint32_t clipped = 0;
	float dc_i, dc_q;

	for (size_t j = 0; j < count; j++) {
		int32_t i = (int32_t)(words[j] << 12) >> 22, q = (int32_t)(words[j] << 22) >> 22;

		sum_i += i;
		sum_q += q;
		clipped += (i >= 511 || i <= -511 || q >= 511 || q <= -511) ? 1U : 0U;
	}
	dc_i = (float)sum_i / (float)count;
	dc_q = (float)sum_q / (float)count;
	st->dc_i = dc_i;
	st->dc_q = dc_q;
	st->clipped = clipped;
	st->segments = segments;

	memset(psd, 0, DSP_NFFT * sizeof(float));
	for (unsigned int s = 0; s < segments; s++) {
		const uint32_t *w = &words[s * DSP_NFFT];

		for (unsigned int k = 0; k < DSP_NFFT; k++) {
			unsigned int r = bitrev[k];

			re[r] = (WORD_I(w[k]) - dc_i) * win[k];
			im[r] = (WORD_Q(w[k]) - dc_q) * win[k];
		}
		fft();
		if (b != NULL) {
			float *seg = b->seg[s];

			for (int i = 0; i < b->n; i++) {
				seg[i] = 0.0f;
			}
			for (unsigned int k = 0; k < DSP_NFFT; k++) {
				float p = (re[k] * re[k] + im[k] * im[k]) * inv_wgain;

				psd[k] += p;
				if (b->ob[k][0] >= 0) {
					seg[b->ob[k][0]] += p * b->w[k][0];
				}
				if (b->ob[k][1] >= 0) {
					seg[b->ob[k][1]] += p * b->w[k][1];
				}
			}
		} else {
			for (unsigned int k = 0; k < DSP_NFFT; k++) {
				psd[k] += (re[k] * re[k] + im[k] * im[k]) * inv_wgain;
			}
		}
	}
	if (segments > 0) {
		float inv = 1.0f / (float)segments;

		for (unsigned int k = 0; k < DSP_NFFT; k++) {
			psd[k] *= inv;
		}
	}
	if (b != NULL) {
		b->last_segments = segments;
	}
}

void dsp_bins_clear(struct dsp_bins *b)
{
	for (int i = 0; i < b->n; i++) {
		b->sum[i] = 0.0f;
		b->peak[i] = 0.0f;
		b->above[i] = 0;
	}
	b->segments = 0;
	b->last_segments = 0;
}

void dsp_bins_eval(struct dsp_bins *b, float thr)
{
	for (int i = 0; i < b->n; i++) {
		if (b->cov[i] < DSP_MIN_COVER) {
			continue;
		}
		float inv = 1.0f / b->cov[i];

		for (uint32_t s = 0; s < b->last_segments; s++) {
			float p = b->seg[s][i] * inv;

			b->sum[i] += p;
			b->peak[i] = MAX(b->peak[i], p);
			b->above[i] += p > thr ? 1U : 0U;
		}
	}
	b->segments += b->last_segments;
	b->last_segments = 0;
}

float dsp_bin_mean(const struct dsp_bins *b, int i)
{
	if (i < 0 || i >= b->n || b->cov[i] < DSP_MIN_COVER || b->segments == 0U) {
		return -1.0f;
	}
	return b->sum[i] / (float)b->segments;
}

float dsp_bin_peak(const struct dsp_bins *b, int i)
{
	if (i < 0 || i >= b->n || b->cov[i] < DSP_MIN_COVER || b->segments == 0U) {
		return -1.0f;
	}
	return b->peak[i];
}

float dsp_bin_duty(const struct dsp_bins *b, int i)
{
	if (i < 0 || i >= b->n || b->cov[i] < DSP_MIN_COVER || b->segments == 0U) {
		return 0.0f;
	}
	return (float)b->above[i] / (float)b->segments;
}

float dsp_band_power(const float *psd, int64_t lo_hz, uint32_t rate_hz, int64_t band_lo_hz,
		     int64_t band_hi_hz, uint32_t half_span_hz, unsigned int guard, float *cover)
{
	uint32_t df = rate_hz / DSP_NFFT;
	int64_t width = band_hi_hz - band_lo_hz;
	float sum = 0.0f, covered = 0.0f;

	*cover = 0.0f;
	if (width <= 0) {
		return -1.0f;
	}
	for (unsigned int k = 0; k < DSP_NFFT; k++) {
		int s = k < DSP_NFFT / 2 ? (int)k : (int)k - DSP_NFFT;
		int64_t lo = lo_hz + (int64_t)s * df - df / 2;
		int64_t hi = lo + df;
		int64_t ov = MIN(hi, band_hi_hz) - MAX(lo, band_lo_hz);

		if (ov <= 0 || !bin_used(k, df, half_span_hz, guard)) {
			continue;
		}
		sum += psd[k] * ((float)ov / (float)df);
		covered += (float)ov;
	}
	*cover = covered / (float)width;
	if (*cover < DSP_MIN_COVER) {
		return -1.0f;
	}
	return sum / *cover;
}

float dsp_db(float p)
{
	return p > 0.0f ? MAX(10.0f * log10f(p), FLOOR_DB) : FLOOR_DB;
}
