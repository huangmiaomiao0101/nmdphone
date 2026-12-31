/*
 * Virtual capacitive multi-touchscreen daemon & client over Linux /dev/uinput.
 *
 * Registers an internal I2C multi-touch Type B device ("fts_ts") with
 * INPUT_PROP_DIRECT so Android EventHub/InputReader attaches a genuine
 * SOURCE_TOUCHSCREEN device (deviceId > 0) to the internal display viewport.
 *
 * Build:
 *   gcc -O2 -Wall -Wextra -std=c11 touch_uinput.c -o touch_uinput
 *
 * Test pure protocol/trajectory core without /dev/uinput:
 *   gcc -O2 -Wall -Wextra -std=c11 -DTOUCH_UINPUT_TEST touch_uinput.c -o test_touch
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#ifndef TOUCH_UINPUT_TEST
#include <dirent.h>
#include <linux/input.h>
#include <linux/uinput.h>
#endif

#define TOUCH_DEFAULT_WIDTH 540
#define TOUCH_DEFAULT_HEIGHT 1200
#define TOUCH_MAX_SLOTS 10
#define TOUCH_DEFAULT_MAJOR 18
#define TOUCH_DEFAULT_PRESSURE 56
#define TOUCH_DEVICE_NAME "fts_ts"

enum touch_cmd_kind {
	CMD_INVALID = 0,
	CMD_PING,
	CMD_QUIT,
	CMD_TAP,
	CMD_SWIPE,
	CMD_DOWN,
	CMD_MOVE,
	CMD_UP,
};

struct touch_cmd {
	enum touch_cmd_kind kind;
	int slot;
	int x1;
	int y1;
	int x2;
	int y2;
	int duration_ms;
	int major;
	int pressure;
};

static int touch_clamp(int val, int lo, int hi)
{
	if (val < lo)
		return lo;
	if (val > hi)
		return hi;
	return val;
}

static bool touch_parse_int(const char *s, int *out)
{
	char *end = NULL;
	long v;

	if (!s || !*s)
		return false;
	errno = 0;
	v = strtol(s, &end, 10);
	if (errno != 0 || end == s || *end != '\0' || v < INT_MIN || v > INT_MAX)
		return false;
	*out = (int)v;
	return true;
}

/* Smooth cubic ease-in-out in integer permille [0, 1000] for step i of n. */
static int touch_smoothstep_permille(int step, int total_steps)
{
	double t;
	double s;

	if (total_steps <= 0 || step <= 0)
		return 0;
	if (step >= total_steps)
		return 1000;
	t = (double)step / (double)total_steps;
	s = t * t * (3.0 - 2.0 * t);
	return touch_clamp((int)(s * 1000.0 + 0.5), 0, 1000);
}

/* Realistic bell-curve pressure modulation across a gesture [0, 1000] -> [28, 72]. */
static int touch_gesture_pressure(int step, int total_steps)
{
	int p = touch_smoothstep_permille(step, total_steps);
	int dist = p <= 500 ? p : (1000 - p); /* 0 at endpoints, 500 at midpoint */
	return touch_clamp(34 + (dist * 32) / 500, 1, 255);
}

/* Realistic contact major diameter across a gesture -> [14, 24]. */
static int touch_gesture_major(int step, int total_steps)
{
	int p = touch_smoothstep_permille(step, total_steps);
	int dist = p <= 500 ? p : (1000 - p);
	return touch_clamp(14 + (dist * 10) / 500, 1, 255);
}

static void touch_lerp_point(int x1, int y1, int x2, int y2,
			     int step, int total_steps,
			     int width, int height,
			     int *out_x, int *out_y)
{
	int f = touch_smoothstep_permille(step, total_steps);
	int x = x1 + ((x2 - x1) * f) / 1000;
	int y = y1 + ((y2 - y1) * f) / 1000;
	*out_x = touch_clamp(x, 0, width > 0 ? width - 1 : 0);
	*out_y = touch_clamp(y, 0, height > 0 ? height - 1 : 0);
}

static bool touch_parse_command(const char *line, int width, int height, struct touch_cmd *out)
{
	char buf[256];
	char *tok[8];
	int ntok = 0;
	char *p;
	size_t len;

	if (!line || !out || width <= 0 || height <= 0)
		return false;
	memset(out, 0, sizeof(*out));
	len = strlen(line);
	if (len >= sizeof(buf))
		return false;
	memcpy(buf, line, len + 1);

	p = buf;
	while (*p && ntok < 8) {
		while (*p && isspace((unsigned char)*p))
			p++;
		if (!*p)
			break;
		tok[ntok++] = p;
		while (*p && !isspace((unsigned char)*p))
			p++;
		if (*p)
			*p++ = '\0';
	}
	if (ntok == 0)
		return false;

	if (strcmp(tok[0], "PING") == 0 && ntok == 1) {
		out->kind = CMD_PING;
		return true;
	}
	if (strcmp(tok[0], "QUIT") == 0 && ntok == 1) {
		out->kind = CMD_QUIT;
		return true;
	}
	if (strcmp(tok[0], "TAP") == 0 && (ntok == 3 || ntok == 4)) {
		int x, y, dur = 55;
		if (!touch_parse_int(tok[1], &x) || !touch_parse_int(tok[2], &y))
			return false;
		if (ntok == 4 && !touch_parse_int(tok[3], &dur))
			return false;
		out->kind = CMD_TAP;
		out->x1 = touch_clamp(x, 0, width - 1);
		out->y1 = touch_clamp(y, 0, height - 1);
		out->duration_ms = touch_clamp(dur, 10, 5000);
		out->major = TOUCH_DEFAULT_MAJOR;
		out->pressure = TOUCH_DEFAULT_PRESSURE;
		return true;
	}
	if (strcmp(tok[0], "SWIPE") == 0 && (ntok == 5 || ntok == 6)) {
		int x1, y1, x2, y2, dur = 300;
		if (!touch_parse_int(tok[1], &x1) || !touch_parse_int(tok[2], &y1) ||
		    !touch_parse_int(tok[3], &x2) || !touch_parse_int(tok[4], &y2))
			return false;
		if (ntok == 6 && !touch_parse_int(tok[5], &dur))
			return false;
		out->kind = CMD_SWIPE;
		out->x1 = touch_clamp(x1, 0, width - 1);
		out->y1 = touch_clamp(y1, 0, height - 1);
		out->x2 = touch_clamp(x2, 0, width - 1);
		out->y2 = touch_clamp(y2, 0, height - 1);
		out->duration_ms = touch_clamp(dur, 20, 10000);
		return true;
	}
	if ((strcmp(tok[0], "DOWN") == 0 || strcmp(tok[0], "MOVE") == 0) &&
	    (ntok == 4 || ntok == 6)) {
		int slot, x, y;
		int major = TOUCH_DEFAULT_MAJOR;
		int pressure = TOUCH_DEFAULT_PRESSURE;
		if (!touch_parse_int(tok[1], &slot) ||
		    !touch_parse_int(tok[2], &x) ||
		    !touch_parse_int(tok[3], &y))
			return false;
		if (slot < 0 || slot >= TOUCH_MAX_SLOTS)
			return false;
		if (ntok == 6 && (!touch_parse_int(tok[4], &major) ||
				  !touch_parse_int(tok[5], &pressure)))
			return false;
		out->kind = strcmp(tok[0], "DOWN") == 0 ? CMD_DOWN : CMD_MOVE;
		out->slot = slot;
		out->x1 = touch_clamp(x, 0, width - 1);
		out->y1 = touch_clamp(y, 0, height - 1);
		out->major = touch_clamp(major, 1, 255);
		out->pressure = touch_clamp(pressure, 1, 255);
		return true;
	}
	if (strcmp(tok[0], "UP") == 0 && ntok == 2) {
		int slot;
		if (!touch_parse_int(tok[1], &slot) || slot < 0 || slot >= TOUCH_MAX_SLOTS)
			return false;
		out->kind = CMD_UP;
		out->slot = slot;
		return true;
	}
	return false;
}

#ifndef TOUCH_UINPUT_TEST

static volatile sig_atomic_t g_stop = 0;

static void on_signal(int sig)
{
	(void)sig;
	g_stop = 1;
}

struct touch_dev {
	int fd;
	int width;
	int height;
	int next_tracking_id;
	int slot_tracking[TOUCH_MAX_SLOTS];
	int active_count;
};

static int emit_ev(int fd, uint16_t type, uint16_t code, int32_t value)
{
	struct input_event ie;
	memset(&ie, 0, sizeof(ie));
	ie.type = type;
	ie.code = code;
	ie.value = value;
	return write(fd, &ie, sizeof(ie)) == (ssize_t)sizeof(ie) ? 0 : -1;
}

static int setup_abs(int fd, uint16_t code, int32_t minv, int32_t maxv, int32_t res)
{
	struct uinput_abs_setup a;
	memset(&a, 0, sizeof(a));
	a.code = code;
	a.absinfo.minimum = minv;
	a.absinfo.maximum = maxv;
	a.absinfo.resolution = res;
	return ioctl(fd, UI_ABS_SETUP, &a);
}

static int touch_dev_open(struct touch_dev *dev, int width, int height,
			  char *event_name, size_t event_name_sz,
			  int *out_major, int *out_minor)
{
	struct uinput_setup us;
	char sysname[128];
	char sysdir[256];
	DIR *dir;
	struct dirent *de;
	int i;

	memset(dev, 0, sizeof(*dev));
	dev->fd = -1;
	dev->width = width;
	dev->height = height;
	dev->next_tracking_id = 1;
	for (i = 0; i < TOUCH_MAX_SLOTS; i++)
		dev->slot_tracking[i] = -1;

	dev->fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
	if (dev->fd < 0)
		return -1;

	if (ioctl(dev->fd, UI_SET_EVBIT, EV_SYN) < 0 ||
	    ioctl(dev->fd, UI_SET_EVBIT, EV_KEY) < 0 ||
	    ioctl(dev->fd, UI_SET_EVBIT, EV_ABS) < 0 ||
	    ioctl(dev->fd, UI_SET_KEYBIT, BTN_TOUCH) < 0 ||
	    ioctl(dev->fd, UI_SET_PROPBIT, INPUT_PROP_DIRECT) < 0) {
		close(dev->fd);
		dev->fd = -1;
		return -1;
	}

	if (setup_abs(dev->fd, ABS_MT_SLOT, 0, TOUCH_MAX_SLOTS - 1, 0) < 0 ||
	    setup_abs(dev->fd, ABS_MT_TRACKING_ID, 0, 65535, 0) < 0 ||
	    setup_abs(dev->fd, ABS_MT_POSITION_X, 0, width - 1, 10) < 0 ||
	    setup_abs(dev->fd, ABS_MT_POSITION_Y, 0, height - 1, 10) < 0 ||
	    setup_abs(dev->fd, ABS_MT_TOUCH_MAJOR, 0, 255, 0) < 0 ||
	    setup_abs(dev->fd, ABS_MT_PRESSURE, 0, 255, 0) < 0) {
		close(dev->fd);
		dev->fd = -1;
		return -1;
	}

	memset(&us, 0, sizeof(us));
	us.id.bustype = BUS_I2C;
	us.id.vendor = 0x2808;
	us.id.product = 0x5452;
	us.id.version = 0x0100;
	snprintf(us.name, sizeof(us.name), "%s", TOUCH_DEVICE_NAME);

	if (ioctl(dev->fd, UI_DEV_SETUP, &us) < 0 ||
	    ioctl(dev->fd, UI_DEV_CREATE) < 0) {
		close(dev->fd);
		dev->fd = -1;
		return -1;
	}

	memset(sysname, 0, sizeof(sysname));
	if (ioctl(dev->fd, UI_GET_SYSNAME(sizeof(sysname)), sysname) < 0) {
		ioctl(dev->fd, UI_DEV_DESTROY);
		close(dev->fd);
		dev->fd = -1;
		return -1;
	}

	/* Locate the exact eventN node and major:minor assigned by the kernel. */
	snprintf(sysdir, sizeof(sysdir), "/sys/devices/virtual/input/%s", sysname);
	event_name[0] = '\0';
	*out_major = -1;
	*out_minor = -1;
	for (i = 0; i < 40 && event_name[0] == '\0'; i++) {
		dir = opendir(sysdir);
		if (dir) {
			while ((de = readdir(dir)) != NULL) {
				if (strncmp(de->d_name, "event", 5) == 0 &&
				    isdigit((unsigned char)de->d_name[5])) {
					char devpath[512];
					FILE *fp;
					int maj = -1, min = -1;
					snprintf(devpath, sizeof(devpath), "%s/%.31s/dev", sysdir, de->d_name);
					fp = fopen(devpath, "r");
					if (fp) {
						if (fscanf(fp, "%d:%d", &maj, &min) == 2) {
							snprintf(event_name, event_name_sz, "%.31s", de->d_name);
							*out_major = maj;
							*out_minor = min;
						}
						fclose(fp);
					}
					break;
				}
			}
			closedir(dir);
		}
		if (event_name[0] == '\0')
			usleep(25000);
	}
	if (event_name[0] == '\0') {
		ioctl(dev->fd, UI_DEV_DESTROY);
		close(dev->fd);
		dev->fd = -1;
		return -1;
	}
	return 0;
}

static void touch_dev_close(struct touch_dev *dev)
{
	if (dev->fd >= 0) {
		ioctl(dev->fd, UI_DEV_DESTROY);
		close(dev->fd);
		dev->fd = -1;
	}
}

static int touch_slot_down(struct touch_dev *dev, int slot, int x, int y, int major, int pressure)
{
	bool was_up = dev->slot_tracking[slot] < 0;
	if (was_up) {
		int tid = dev->next_tracking_id++;
		if (dev->next_tracking_id > 65000)
			dev->next_tracking_id = 1;
		dev->slot_tracking[slot] = tid;
		dev->active_count++;
	}
	if (emit_ev(dev->fd, EV_ABS, ABS_MT_SLOT, slot) < 0)
		return -1;
	if (was_up && emit_ev(dev->fd, EV_ABS, ABS_MT_TRACKING_ID, dev->slot_tracking[slot]) < 0)
		return -1;
	if (emit_ev(dev->fd, EV_ABS, ABS_MT_POSITION_X, x) < 0 ||
	    emit_ev(dev->fd, EV_ABS, ABS_MT_POSITION_Y, y) < 0 ||
	    emit_ev(dev->fd, EV_ABS, ABS_MT_TOUCH_MAJOR, major) < 0 ||
	    emit_ev(dev->fd, EV_ABS, ABS_MT_PRESSURE, pressure) < 0)
		return -1;
	if (was_up && dev->active_count == 1 && emit_ev(dev->fd, EV_KEY, BTN_TOUCH, 1) < 0)
		return -1;
	return emit_ev(dev->fd, EV_SYN, SYN_REPORT, 0);
}

static int touch_slot_up(struct touch_dev *dev, int slot)
{
	if (dev->slot_tracking[slot] < 0)
		return 0;
	dev->slot_tracking[slot] = -1;
	if (dev->active_count > 0)
		dev->active_count--;
	if (emit_ev(dev->fd, EV_ABS, ABS_MT_SLOT, slot) < 0 ||
	    emit_ev(dev->fd, EV_ABS, ABS_MT_TRACKING_ID, -1) < 0)
		return -1;
	if (dev->active_count == 0 && emit_ev(dev->fd, EV_KEY, BTN_TOUCH, 0) < 0)
		return -1;
	return emit_ev(dev->fd, EV_SYN, SYN_REPORT, 0);
}

static int touch_exec_tap(struct touch_dev *dev, const struct touch_cmd *cmd)
{
	int half_us = (cmd->duration_ms * 1000) / 2;
	if (touch_slot_down(dev, 0, cmd->x1, cmd->y1, cmd->major, cmd->pressure) < 0)
		return -1;
	usleep((useconds_t)half_us);
	if (touch_slot_down(dev, 0, cmd->x1, cmd->y1, cmd->major + 1, cmd->pressure + 2) < 0)
		return -1;
	usleep((useconds_t)half_us);
	return touch_slot_up(dev, 0);
}

static int touch_exec_swipe(struct touch_dev *dev, const struct touch_cmd *cmd)
{
	/* ~60 Hz sample cadence (16 ms per step), minimum 4 steps. */
	int steps = cmd->duration_ms / 16;
	int step_us;
	int i;

	if (steps < 4)
		steps = 4;
	if (steps > 400)
		steps = 400;
	step_us = (cmd->duration_ms * 1000) / steps;

	for (i = 0; i <= steps; i++) {
		int x, y;
		int major = touch_gesture_major(i, steps);
		int pressure = touch_gesture_pressure(i, steps);
		touch_lerp_point(cmd->x1, cmd->y1, cmd->x2, cmd->y2,
				 i, steps, dev->width, dev->height, &x, &y);
		if (touch_slot_down(dev, 0, x, y, major, pressure) < 0)
			return -1;
		if (i < steps)
			usleep((useconds_t)step_us);
	}
	return touch_slot_up(dev, 0);
}

static int run_client(const char *sock_path, int argc, char **argv, int start_idx)
{
	int fd;
	struct sockaddr_un addr;
	char msg[256];
	char resp[256];
	size_t off = 0;
	ssize_t n;
	int i;

	if (start_idx >= argc || strlen(sock_path) >= sizeof(addr.sun_path))
		return 2;

	for (i = start_idx; i < argc; i++) {
		int w = snprintf(msg + off, sizeof(msg) - off, "%s%s",
				 i == start_idx ? "" : " ", argv[i]);
		if (w < 0 || (size_t)w >= sizeof(msg) - off - 2)
			return 2;
		off += (size_t)w;
	}
	msg[off++] = '\n';
	msg[off] = '\0';

	fd = socket(AF_UNIX, SOCK_STREAM, 0);
	if (fd < 0)
		return 1;
	memset(&addr, 0, sizeof(addr));
	addr.sun_family = AF_UNIX;
	snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sock_path);
	if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
		perror("connect");
		close(fd);
		return 1;
	}
	if (write(fd, msg, off) != (ssize_t)off) {
		close(fd);
		return 1;
	}
	n = read(fd, resp, sizeof(resp) - 1);
	close(fd);
	if (n <= 0)
		return 1;
	resp[n] = '\0';
	fputs(resp, stdout);
	return strncmp(resp, "OK", 2) == 0 ? 0 : 1;
}

static int run_daemon(int width, int height, const char *sock_path, const char *ready_file)
{
	struct touch_dev dev;
	char event_name[64];
	int maj = -1, min = -1;
	int srv = -1;
	struct sockaddr_un addr;

	if (strlen(sock_path) >= sizeof(addr.sun_path)) {
		fprintf(stderr, "socket path too long\n");
		return 2;
	}

	signal(SIGTERM, on_signal);
	signal(SIGINT, on_signal);
	signal(SIGPIPE, SIG_IGN);

	if (touch_dev_open(&dev, width, height, event_name, sizeof(event_name), &maj, &min) < 0) {
		perror("touch_dev_open");
		return 1;
	}

	unlink(sock_path);
	srv = socket(AF_UNIX, SOCK_STREAM, 0);
	if (srv < 0) {
		perror("socket");
		touch_dev_close(&dev);
		return 1;
	}
	memset(&addr, 0, sizeof(addr));
	addr.sun_family = AF_UNIX;
	snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", sock_path);
	if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) < 0 ||
	    chmod(sock_path, 0600) < 0 ||
	    listen(srv, 8) < 0) {
		perror("bind/listen");
		close(srv);
		unlink(sock_path);
		touch_dev_close(&dev);
		return 1;
	}

	if (ready_file && *ready_file) {
		char tmp[512];
		FILE *fp;
		snprintf(tmp, sizeof(tmp), "%s.tmp", ready_file);
		fp = fopen(tmp, "w");
		if (fp) {
			fprintf(fp, "EVENT=%s\nMAJOR=%d\nMINOR=%d\nWIDTH=%d\nHEIGHT=%d\nPID=%d\n",
				event_name, maj, min, width, height, (int)getpid());
			fclose(fp);
			rename(tmp, ready_file);
		}
	}

	while (!g_stop) {
		fd_set rfds;
		struct timeval tv;
		int rc;

		FD_ZERO(&rfds);
		FD_SET(srv, &rfds);
		tv.tv_sec = 0;
		tv.tv_usec = 250000;
		rc = select(srv + 1, &rfds, NULL, NULL, &tv);
		if (rc <= 0)
			continue;

		int cfd = accept(srv, NULL, NULL);
		if (cfd < 0)
			continue;
		char line[256];
		ssize_t n = read(cfd, line, sizeof(line) - 1);
		if (n > 0) {
			struct touch_cmd cmd;
			char reply[128];
			line[n] = '\0';
			if (!touch_parse_command(line, dev.width, dev.height, &cmd)) {
				snprintf(reply, sizeof(reply), "ERR invalid command\n");
			} else if (cmd.kind == CMD_PING) {
				snprintf(reply, sizeof(reply), "OK %s %s %d %d\n",
					 TOUCH_DEVICE_NAME, event_name, dev.width, dev.height);
			} else if (cmd.kind == CMD_QUIT) {
				snprintf(reply, sizeof(reply), "OK bye\n");
				g_stop = 1;
			} else if (cmd.kind == CMD_TAP) {
				snprintf(reply, sizeof(reply), "%s\n",
					 touch_exec_tap(&dev, &cmd) == 0 ? "OK" : "ERR io");
			} else if (cmd.kind == CMD_SWIPE) {
				snprintf(reply, sizeof(reply), "%s\n",
					 touch_exec_swipe(&dev, &cmd) == 0 ? "OK" : "ERR io");
			} else if (cmd.kind == CMD_DOWN || cmd.kind == CMD_MOVE) {
				snprintf(reply, sizeof(reply), "%s\n",
					 touch_slot_down(&dev, cmd.slot, cmd.x1, cmd.y1,
							 cmd.major, cmd.pressure) == 0 ? "OK" : "ERR io");
			} else if (cmd.kind == CMD_UP) {
				snprintf(reply, sizeof(reply), "%s\n",
					 touch_slot_up(&dev, cmd.slot) == 0 ? "OK" : "ERR io");
			} else {
				snprintf(reply, sizeof(reply), "ERR unsupported\n");
			}
			{
				ssize_t wr = write(cfd, reply, strlen(reply));
				(void)wr;
			}
		}
		close(cfd);
	}

	close(srv);
	unlink(sock_path);
	if (ready_file && *ready_file)
		unlink(ready_file);
	touch_dev_close(&dev);
	return 0;
}

int main(int argc, char **argv)
{
	int width = TOUCH_DEFAULT_WIDTH;
	int height = TOUCH_DEFAULT_HEIGHT;
	const char *sock_path = "/run/nmdphone-touch.sock";
	const char *ready_file = NULL;
	int i;

	if (argc >= 3 && strcmp(argv[1], "--send") == 0)
		return run_client(argv[2], argc, argv, 3);

	for (i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--width") == 0 && i + 1 < argc) {
			if (!touch_parse_int(argv[++i], &width) || width < 64 || width > 8192)
				return 2;
		} else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc) {
			if (!touch_parse_int(argv[++i], &height) || height < 64 || height > 8192)
				return 2;
		} else if (strcmp(argv[i], "--sock") == 0 && i + 1 < argc) {
			sock_path = argv[++i];
		} else if (strcmp(argv[i], "--ready-file") == 0 && i + 1 < argc) {
			ready_file = argv[++i];
		} else {
			fprintf(stderr, "Usage: %s [--width W] [--height H] [--sock PATH] [--ready-file PATH]\n"
					"       %s --send SOCK CMD [ARGS...]\n", argv[0], argv[0]);
			return 2;
		}
	}
	return run_daemon(width, height, sock_path, ready_file);
}

#else /* TOUCH_UINPUT_TEST */

#include <assert.h>

int main(void)
{
	struct touch_cmd cmd;
	int x, y;

	/* Clamping & smoothstep endpoints/midpoint */
	assert(touch_clamp(-5, 0, 100) == 0);
	assert(touch_clamp(150, 0, 100) == 100);
	assert(touch_smoothstep_permille(0, 10) == 0);
	assert(touch_smoothstep_permille(5, 10) == 500);
	assert(touch_smoothstep_permille(10, 10) == 1000);
	assert(touch_smoothstep_permille(2, 10) < 200);
	assert(touch_smoothstep_permille(8, 10) > 800);

	/* Pressure & major curves stay in valid range and peak near midpoint */
	assert(touch_gesture_pressure(0, 20) < touch_gesture_pressure(10, 20));
	assert(touch_gesture_pressure(20, 20) < touch_gesture_pressure(10, 20));
	assert(touch_gesture_major(0, 20) < touch_gesture_major(10, 20));

	/* Lerp bounds */
	touch_lerp_point(100, 200, 500, 1000, 0, 10, 540, 1200, &x, &y);
	assert(x == 100 && y == 200);
	touch_lerp_point(100, 200, 500, 1000, 5, 10, 540, 1200, &x, &y);
	assert(x == 300 && y == 600);
	touch_lerp_point(100, 200, 999, 2000, 10, 10, 540, 1200, &x, &y);
	assert(x == 539 && y == 1199);

	/* Command parsing: valid cases */
	assert(touch_parse_command("PING\n", 540, 1200, &cmd) && cmd.kind == CMD_PING);
	assert(touch_parse_command("QUIT", 540, 1200, &cmd) && cmd.kind == CMD_QUIT);
	assert(touch_parse_command("TAP 270 600", 540, 1200, &cmd));
	assert(cmd.kind == CMD_TAP && cmd.x1 == 270 && cmd.y1 == 600 && cmd.duration_ms == 55);
	assert(touch_parse_command("TAP 9999 -5 120", 540, 1200, &cmd));
	assert(cmd.x1 == 539 && cmd.y1 == 0 && cmd.duration_ms == 120);
	assert(touch_parse_command("SWIPE 100 900 400 300 350", 540, 1200, &cmd));
	assert(cmd.kind == CMD_SWIPE && cmd.x1 == 100 && cmd.y2 == 300 && cmd.duration_ms == 350);
	assert(touch_parse_command("DOWN 0 120 240 20 64", 540, 1200, &cmd));
	assert(cmd.kind == CMD_DOWN && cmd.slot == 0 && cmd.major == 20 && cmd.pressure == 64);
	assert(touch_parse_command("MOVE 0 130 250", 540, 1200, &cmd) && cmd.kind == CMD_MOVE);
	assert(touch_parse_command("UP 0", 540, 1200, &cmd) && cmd.kind == CMD_UP);

	/* Command parsing: invalid / out-of-range rejections */
	assert(!touch_parse_command("", 540, 1200, &cmd));
	assert(!touch_parse_command("TAP 10", 540, 1200, &cmd));
	assert(!touch_parse_command("TAP abc 10", 540, 1200, &cmd));
	assert(!touch_parse_command("DOWN 10 100 100", 540, 1200, &cmd));
	assert(!touch_parse_command("UP -1", 540, 1200, &cmd));
	assert(!touch_parse_command("SWIPE 1 2 3", 540, 1200, &cmd));
	assert(!touch_parse_command("UNKNOWN 1 2", 540, 1200, &cmd));

	printf("touch_uinput_test: all assertions passed\n");
	return 0;
}

#endif
