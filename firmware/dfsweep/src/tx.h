/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Band-locked transmit (CONFIG_APP_TX): TX and TXW commands. A waveform is
 * synthesised (or uploaded) into the dump bank and looped gapless through the
 * TX DAC at 80 MS/s. Everything it emits, the LO leakage and the IQ image
 * included, must fall inside the 2.4 GHz ISM band (2400-2483.5 MHz less a
 * guard); anything else is refused.
 */

#ifndef DFSWEEP_TX_H_
#define DFSWEEP_TX_H_

#include <stdbool.h>

#if defined(CONFIG_APP_TX)

/* Register TX and TXW (before proto_init()). */
void tx_init(void);

/* Whether the radio came up; TX refuses with ERR,TX,noradio until it is set. */
void tx_set_radio(bool ok);

/* A TX request is waiting: a running DWELL should end so the loop can serve it. */
bool tx_pending(void);

/*
 * Run a requested transmission (and any that replaces it) on the loop thread.
 * @return true if the radio was used: the caller's tuning cache is stale.
 */
bool tx_poll(void);

#else

static inline void tx_init(void)
{
}
static inline void tx_set_radio(bool ok)
{
	(void)ok;
}
static inline bool tx_pending(void)
{
	return false;
}
static inline bool tx_poll(void)
{
	return false;
}

#endif

#endif /* DFSWEEP_TX_H_ */
