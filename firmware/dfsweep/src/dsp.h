/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Spectrum of one burst (Welch average of Hann-windowed 256-point FFTs, as
 * esp-sdr-zephyr/apps/capture), band power, and 1 MHz bins for E records.
 *
 * Power unit: full scale. A complex tone of amplitude 512 (the 10-bit ADC's
 * full scale) on both I and Q is 1.0, 0 dBFS. psd[k] sums to the burst's mean
 * power after DC removal.
 */

#ifndef DFSWEEP_DSP_H_
#define DFSWEEP_DSP_H_

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define DSP_NFFT     256
#define DSP_MAX_BINS 48
#define DSP_MAX_SEGS (CONFIG_APP_SAMPLES / DSP_NFFT)
/* An output bin (or band) needs this fraction of its width measured to count. */
#define DSP_MIN_COVER 0.5f

struct dsp_burst_stats {
	float dc_i, dc_q;
	uint32_t clipped;
	uint32_t segments;
};

/* 1 MHz (bin_hz) output bins over [f0, f0 + n * bin_hz) for one LO position. */
struct dsp_bins {
	int n;
	/* Each FFT bin feeds at most two output bins (FFT bins are narrower than 1 MHz). */
	int8_t ob[DSP_NFFT][2];
	float w[DSP_NFFT][2];
	/* Measured fraction of each output bin's width (DC guard, span edges). */
	float cov[DSP_MAX_BINS];
	/* Accumulated over every segment of every burst of the step. */
	float sum[DSP_MAX_BINS];
	float peak[DSP_MAX_BINS];
	uint16_t above[DSP_MAX_BINS];
	uint32_t segments;
	/* Segment powers of the last burst, for dsp_bins_eval(). */
	float seg[DSP_MAX_SEGS][DSP_MAX_BINS];
	uint32_t last_segments;
};

void dsp_init(void);

/*
 * Map FFT bins of a capture at @p lo_hz, @p rate_hz to output bins, leaving
 * out |k| <= guard around the LO and bins beyond @p half_span_hz. Clears the
 * accumulators.
 */
void dsp_bins_setup(struct dsp_bins *b, int64_t lo_hz, uint32_t rate_hz, int64_t f0_hz,
		    uint32_t bin_hz, int n, uint32_t half_span_hz, unsigned int guard);

/*
 * Welch spectrum of one burst into @p psd (DSP_NFFT, natural FFT order),
 * DC and clipping statistics into @p st. With @p b, also the per-segment
 * output bin powers (then call dsp_bins_eval()).
 */
void dsp_burst(const uint32_t *words, size_t count, float *psd, struct dsp_burst_stats *st,
	       struct dsp_bins *b);

/* Clear the accumulators (sum, peak, duty counts) and keep the bin map. */
void dsp_bins_clear(struct dsp_bins *b);

/* Fold the last burst's segments into peak and duty counts against @p thr (power per bin). */
void dsp_bins_eval(struct dsp_bins *b, float thr);

/* Mean power of output bin @p i over the step so far (extrapolated to the full bin), or < 0. */
float dsp_bin_mean(const struct dsp_bins *b, int i);
/* Peak segment power of output bin @p i, or < 0. */
float dsp_bin_peak(const struct dsp_bins *b, int i);
/* Fraction of segments above the threshold, 0 to 1. */
float dsp_bin_duty(const struct dsp_bins *b, int i);

/*
 * Power in [band_lo_hz, band_hi_hz) from a psd at @p lo_hz, with the same
 * exclusions as dsp_bins_setup(), extrapolated over the excluded part.
 * @p cover is set to the measured fraction; the result is < 0 below
 * DSP_MIN_COVER.
 */
float dsp_band_power(const float *psd, int64_t lo_hz, uint32_t rate_hz, int64_t band_lo_hz,
		     int64_t band_hi_hz, uint32_t half_span_hz, unsigned int guard, float *cover);

/* 10 log10(p), floored at -150 dB. */
float dsp_db(float p);

#endif /* DFSWEEP_DSP_H_ */
