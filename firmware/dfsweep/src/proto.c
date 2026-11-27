/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Record output and command input over USB CDC-ACM, per docs/protocol.md.
 *
 * Every line is built in the caller's rec_t and queued whole into one output
 * ring under a mutex, so lines from different threads never interleave. The
 * CDC-ACM callback drains the ring into the USB FIFO. When the ring has no
 * room (host not reading), the line is dropped and counted in `odrop`; the
 * caller never waits more than the mutex hold time of another rec_end().
 * While no host holds the port open (DTR low) lines are discarded and
 * counted in `nohost` instead, so a host that connects gets fresh records
 * (and an `H` right away), not a buffer full of old ones.
 */

#include "proto.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include <zephyr/app_version.h>
#include <zephyr/device.h>
#include <zephyr/drivers/hwinfo.h>
#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>
#include <zephyr/sys/ring_buffer.h>

#include "app_usb.h"

#define MAX_CMDS     16
#define MAX_COUNTERS 10
#define MAX_ARGS     24
#define LINE_IN_MAX  256
#define CMD_QUEUE    4

#define BEAT_PRIO K_PRIO_PREEMPT(2)
#define CMD_PRIO  K_PRIO_PREEMPT(3)

static const struct device *const uart = DEVICE_DT_GET(DT_NODELABEL(cdc_acm_uart0));

static const char *volatile s_rx_id = "unknown";
static K_MUTEX_DEFINE(s_tx_lock);
static atomic_t s_odrop, s_lines, s_cmds, s_nohost, s_host;

RING_BUF_DECLARE(s_tx_ring, CONFIG_APP_TX_RING_SIZE);

struct line_in {
	char s[LINE_IN_MAX];
};
K_MSGQ_DEFINE(s_cmd_q, sizeof(struct line_in), CMD_QUEUE, 4);

static struct {
	const char *name;
	proto_cmd_fn fn;
} s_cmds_tab[MAX_CMDS];
static int s_ncmds;
static struct {
	const char *key;
	volatile uint32_t *val;
} s_ctr[MAX_COUNTERS];
static int s_nctr;

int64_t proto_now_us(void)
{
	return (int64_t)k_cyc_to_us_floor64(k_cycle_get_64());
}

void proto_set_rx_id(const char *rx_id)
{
	s_rx_id = rx_id;
}

const char *proto_rx_id(void)
{
	return s_rx_id;
}

/* ---------------------------------------------------------------- line building */

static void rec_putc(rec_t *r, char c)
{
	if (r->len + 2 < REC_MAX) { /* keep room for '\n' and NUL */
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
	rec_begin_at(r, type, proto_now_us());
}

void rec_u64(rec_t *r, uint64_t v)
{
	char tmp[24];

	snprintf(tmp, sizeof(tmp), ",%" PRIu64, v);
	rec_puts(r, tmp);
}

void rec_u32(rec_t *r, uint32_t v)
{
	char tmp[16];

	snprintf(tmp, sizeof(tmp), ",%" PRIu32, v);
	rec_puts(r, tmp);
}

void rec_i32(rec_t *r, int32_t v)
{
	char tmp[16];

	snprintf(tmp, sizeof(tmp), ",%" PRId32, v);
	rec_puts(r, tmp);
}

void rec_fixed1(rec_t *r, int32_t tenths)
{
	char tmp[20];
	uint32_t a = tenths < 0 ? (uint32_t)(-(int64_t)tenths) : (uint32_t)tenths;

	snprintf(tmp, sizeof(tmp), ",%s%" PRIu32 ".%" PRIu32, tenths < 0 ? "-" : "", a / 10U,
		 a % 10U);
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
	bool ok = false;

	if (r->overflow) {
		atomic_inc(&s_odrop);
		return false;
	}
	r->buf[r->len++] = '\n';
	if (!atomic_get(&s_host)) {
		atomic_inc(&s_nohost);
		return false;
	}
	/* Never block for long: with no host reading, the ring fills and lines are dropped. */
	if (k_mutex_lock(&s_tx_lock, K_MSEC(20)) == 0) {
		if (ring_buf_space_get(&s_tx_ring) >= r->len) {
			(void)ring_buf_put(&s_tx_ring, (const uint8_t *)r->buf, r->len);
			ok = true;
		}
		k_mutex_unlock(&s_tx_lock);
	}
	if (ok) {
		atomic_inc(&s_lines);
		uart_irq_tx_enable(uart);
	} else {
		atomic_inc(&s_odrop);
	}
	return ok;
}

/* ---------------------------------------------------------------- USB side */

/* Runs in the CDC-ACM work queue: the only reader of the ring and of the RX FIFO. */
static void uart_cb(const struct device *dev, void *user_data)
{
	static char line[LINE_IN_MAX];
	static size_t len;
	static bool overlong;

	ARG_UNUSED(user_data);

	while (true) {
		uart_irq_update(dev);
		if (uart_irq_is_pending(dev) <= 0) {
			break;
		}

		if (uart_irq_rx_ready(dev)) {
			uint8_t buf[64];
			int n = uart_fifo_read(dev, buf, sizeof(buf));

			for (int i = 0; i < n; i++) {
				char c = (char)buf[i];

				if (c == '\n' || c == '\r') {
					if (len && !overlong) {
						struct line_in in;

						memcpy(in.s, line, len);
						in.s[len] = '\0';
						/* A full queue drops the command; the host sees no ACK. */
						(void)k_msgq_put(&s_cmd_q, &in, K_NO_WAIT);
					}
					len = 0;
					overlong = false;
				} else if (len + 1 < sizeof(line)) {
					line[len++] = c;
				} else {
					overlong = true; /* overlong line: discard */
				}
			}
		}

		int space = uart_irq_tx_ready(dev);

		if (space > 0) {
			uint8_t *data;
			uint32_t n = MIN(ring_buf_get_ptr(&s_tx_ring, &data, 0), (uint32_t)space);

			if (n == 0U) {
				uart_irq_tx_disable(dev);
				/* A line queued between the claim and the disable re-arms it. */
				if (!ring_buf_is_empty(&s_tx_ring)) {
					uart_irq_tx_enable(dev);
				}
				break;
			}
			int sent = uart_fifo_fill(dev, data, (int)n);

			if (sent > 0) {
				ring_buf_consume(&s_tx_ring, (size_t)sent);
			} else {
				break;
			}
		}
	}
}

/* ---------------------------------------------------------------- built-in records */

void proto_send_hello(void)
{
	uint8_t mac[6] = {0};
	rec_t r;

	(void)hwinfo_get_device_id(mac, sizeof(mac));
	rec_begin(&r, "H");
	rec_str(&r, s_rx_id);
	rec_str(&r, CONFIG_SOC);
	rec_str(&r, APP_VERSION_STRING);
	rec_mac(&r, mac);
	rec_end(&r);
}

static void counter(rec_t *r, const char *key, uint32_t v)
{
	char tmp[40];

	snprintf(tmp, sizeof(tmp), "%s=%" PRIu32, key, v);
	rec_str(r, tmp);
}

void proto_send_counters(void)
{
	rec_t r;

	rec_begin(&r, "N");
	counter(&r, "lines", (uint32_t)atomic_get(&s_lines));
	counter(&r, "odrop", (uint32_t)atomic_get(&s_odrop));
	counter(&r, "cmds", (uint32_t)atomic_get(&s_cmds));
	counter(&r, "nohost", (uint32_t)atomic_get(&s_nohost));
	for (int i = 0; i < s_nctr; i++) {
		counter(&r, s_ctr[i].key, *s_ctr[i].val);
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

static void cmd_ping(int argc, char **argv)
{
	proto_ack(argc, argv);
}

static void cmd_ver(int argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	proto_send_hello();
}

static void cmd_stat(int argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);
	proto_send_counters();
}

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

/* ---------------------------------------------------------------- threads */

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
			atomic_inc(&s_cmds);
			s_cmds_tab[i].fn(argc, argv);
			return;
		}
	}
	proto_err(argv[0], "unknown");
}

static void cmd_thread(void *a, void *b, void *c)
{
	struct line_in in;

	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		(void)k_msgq_get(&s_cmd_q, &in, K_FOREVER);
		dispatch(in.s);
	}
}

static bool host_present(void)
{
	uint32_t dtr = 0;

	return uart_line_ctrl_get(uart, UART_LINE_CTRL_DTR, &dtr) == 0 && dtr != 0U;
}

static void beat_thread(void *a, void *b, void *c)
{
	int64_t next = k_uptime_get();
	uint32_t k = 0;
	bool was_present = false;

	ARG_UNUSED(a);
	ARG_UNUSED(b);
	ARG_UNUSED(c);
	for (;;) {
		next += 100;
		k_sleep(K_TIMEOUT_ABS_MS(next));

		bool present = host_present();

		atomic_set(&s_host, present);
		if (present && !was_present) {
			/* A host just opened the port: introduce ourselves. */
			proto_send_hello();
		}
		was_present = present;

		rec_t r;

		rec_begin(&r, "T");
		rec_end(&r);
		k++;
		if (k % 50 == 0) {
			proto_send_counters();
		}
		if (k % 100 == 0) {
			proto_send_hello();
		}
	}
}

K_THREAD_STACK_DEFINE(s_cmd_stack, 3072);
K_THREAD_STACK_DEFINE(s_beat_stack, 2048);
static struct k_thread s_cmd_thread, s_beat_thread;

void proto_init(const char *rx_id)
{
	s_rx_id = rx_id;

	proto_register_cmd("PING", cmd_ping);
	proto_register_cmd("VER", cmd_ver);
	proto_register_cmd("STAT", cmd_stat);

	if (!device_is_ready(uart)) {
		printk("dfsweep: CDC-ACM device not ready\n");
	}
	uart_irq_callback_user_data_set(uart, uart_cb, NULL);
	uart_irq_rx_enable(uart);
	if (app_usb_init() != 0) {
		printk("dfsweep: USB init failed\n");
	}

	k_thread_create(&s_cmd_thread, s_cmd_stack, K_THREAD_STACK_SIZEOF(s_cmd_stack), cmd_thread,
			NULL, NULL, NULL, CMD_PRIO, 0, K_NO_WAIT);
	k_thread_name_set(&s_cmd_thread, "proto_cmd");
	k_thread_create(&s_beat_thread, s_beat_stack, K_THREAD_STACK_SIZEOF(s_beat_stack),
			beat_thread, NULL, NULL, NULL, BEAT_PRIO, 0, K_NO_WAIT);
	k_thread_name_set(&s_beat_thread, "proto_beat");
	/* Dropped (nohost) unless a host already holds the port; repeated when one opens it. */
	proto_send_hello();
}
