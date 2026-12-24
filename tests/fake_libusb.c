/* The part of libusb 1.0 that SANE's USB layer calls, with one scanner behind
 * it: fake_usb.py, on the localhost port in FAKE_USB_PORT. fake_usb.py builds
 * this and has the dynamic linker load it in place of the real library.
 *
 * Every call that concerns the scanner is one request (a letter, the length
 * and the data) and one reply (a status, the length and the data); numbers
 * are 32 bits, big-endian. */

#include <arpa/inet.h>
#include <libusb.h>
#include <netinet/in.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

enum { VENDOR = 0x04c5, IX500 = 0x132b, BULK_IN = 0x81, BULK_OUT = 0x02 };

struct libusb_device { int unused; };
struct libusb_device_handle { int unused; };

static struct libusb_device scanner;
static struct libusb_device_handle handle;

static int
transfer (int fd, void *data, size_t len, int out)
{
  char *at = data;

  while (len)
    {
      ssize_t n = out ? send (fd, at, len, 0) : recv (fd, at, len, 0);
      if (n <= 0)
        return 0;
      at += n;
      len -= (size_t) n;
    }
  return 1;
}

static int
connection (void)
{
  static int fd = -1;
  struct sockaddr_in to = { .sin_family = AF_INET };
  const char *port = getenv ("FAKE_USB_PORT");

  if (fd >= 0 || !port)
    return fd;
  to.sin_addr.s_addr = htonl (INADDR_LOOPBACK);
  to.sin_port = htons ((unsigned short) atoi (port));
  fd = socket (AF_INET, SOCK_STREAM, 0);
  if (connect (fd, (struct sockaddr *) &to, sizeof (to)))
    {
      close (fd);
      fd = -1;
    }
  return fd;
}

/* One request and its reply: the reply's data goes into in, at most room
 * bytes, its length into *got. */
static int
ask (char what, const void *out, uint32_t len, void *in, uint32_t room, int *got)
{
  int fd = connection ();
  uint32_t head[2] = { 0, htonl (len) };

  *got = 0;
  if (fd < 0 || !transfer (fd, &what, 1, 1) || !transfer (fd, &head[1], 4, 1)
      || !transfer (fd, (void *) out, len, 1) || !transfer (fd, head, sizeof (head), 0)
      || ntohl (head[1]) > room || !transfer (fd, in, ntohl (head[1]), 0))
    return LIBUSB_ERROR_NO_DEVICE;
  *got = (int) ntohl (head[1]);
  return (int) ntohl (head[0]);
}

static int
status_of (char what)
{
  int got;

  return ask (what, "", 0, NULL, 0, &got);
}

ssize_t LIBUSB_CALL
libusb_get_device_list (libusb_context *ctx, libusb_device ***list)
{
  int found = status_of ('L') == 1;  /* the number of scanners plugged in */

  (void) ctx;
  *list = calloc (2, sizeof (**list));
  if (found)
    (*list)[0] = &scanner;
  return found;
}

void LIBUSB_CALL
libusb_free_device_list (libusb_device **list, int unref)
{
  (void) unref;
  free (list);
}

int LIBUSB_CALL
libusb_get_device_descriptor (libusb_device *dev, struct libusb_device_descriptor *desc)
{
  (void) dev;
  memset (desc, 0, sizeof (*desc));
  desc->idVendor = VENDOR;
  desc->idProduct = IX500;
  desc->bDeviceClass = LIBUSB_CLASS_VENDOR_SPEC;
  desc->bNumConfigurations = 1;
  return 0;
}

int LIBUSB_CALL
libusb_get_config_descriptor (libusb_device *dev, uint8_t index,
  struct libusb_config_descriptor **config)
{
  static const struct libusb_endpoint_descriptor endpoints[] = {
    { .bEndpointAddress = BULK_IN, .bmAttributes = LIBUSB_TRANSFER_TYPE_BULK },
    { .bEndpointAddress = BULK_OUT, .bmAttributes = LIBUSB_TRANSFER_TYPE_BULK } };
  static const struct libusb_interface_descriptor setting = {
    .bNumEndpoints = 2, .bInterfaceClass = LIBUSB_CLASS_VENDOR_SPEC,
    .endpoint = endpoints };
  static const struct libusb_interface interface = {
    .altsetting = &setting, .num_altsetting = 1 };
  static struct libusb_config_descriptor only = {
    .bNumInterfaces = 1, .bConfigurationValue = 1, .interface = &interface };

  (void) dev;
  (void) index;
  *config = &only;
  return 0;
}

int LIBUSB_CALL
libusb_open (libusb_device *dev, libusb_device_handle **opened)
{
  (void) dev;
  *opened = &handle;
  return 0;
}

int LIBUSB_CALL
libusb_get_configuration (libusb_device_handle *dev, int *config)
{
  (void) dev;
  *config = 1;
  return 0;
}

int LIBUSB_CALL
libusb_claim_interface (libusb_device_handle *dev, int interface)
{
  (void) dev;
  (void) interface;
  return status_of ('C');
}

int LIBUSB_CALL
libusb_bulk_transfer (libusb_device_handle *dev, unsigned char endpoint,
  unsigned char *data, int length, int *transferred, unsigned int timeout)
{
  uint32_t want = htonl ((uint32_t) length);
  int got, ret;

  (void) dev;
  (void) timeout;
  if (endpoint & LIBUSB_ENDPOINT_IN)
    return ask ('R', &want, sizeof (want), data, (uint32_t) length, transferred);
  ret = ask ('W', data, (uint32_t) length, NULL, 0, &got);
  *transferred = ret ? 0 : length;
  return ret;
}

/* what needs no answer from the scanner */
int LIBUSB_CALL libusb_init (libusb_context **ctx) { if (ctx) *ctx = NULL; return 0; }
void LIBUSB_CALL libusb_exit (libusb_context *ctx) { (void) ctx; }
int LIBUSB_CALLV libusb_set_option (libusb_context *ctx, enum libusb_option option, ...)
{ (void) ctx; (void) option; return 0; }
const char * LIBUSB_CALL libusb_strerror (int code) { (void) code; return "fake error"; }
libusb_device * LIBUSB_CALL libusb_ref_device (libusb_device *dev) { return dev; }
void LIBUSB_CALL libusb_unref_device (libusb_device *dev) { (void) dev; }
uint8_t LIBUSB_CALL libusb_get_bus_number (libusb_device *dev) { (void) dev; return 1; }
uint8_t LIBUSB_CALL libusb_get_device_address (libusb_device *dev) { (void) dev; return 2; }
void LIBUSB_CALL libusb_free_config_descriptor (struct libusb_config_descriptor *config)
{ (void) config; }
void LIBUSB_CALL libusb_close (libusb_device_handle *dev) { (void) dev; }
int LIBUSB_CALL libusb_set_configuration (libusb_device_handle *dev, int config)
{ (void) dev; (void) config; return 0; }
int LIBUSB_CALL libusb_release_interface (libusb_device_handle *dev, int interface)
{ (void) dev; (void) interface; return 0; }
int LIBUSB_CALL libusb_set_interface_alt_setting (libusb_device_handle *dev,
  int interface, int setting)
{ (void) dev; (void) interface; (void) setting; return 0; }
int LIBUSB_CALL libusb_clear_halt (libusb_device_handle *dev, unsigned char endpoint)
{ (void) dev; (void) endpoint; return 0; }
int LIBUSB_CALL libusb_reset_device (libusb_device_handle *dev) { (void) dev; return 0; }
int LIBUSB_CALL libusb_control_transfer (libusb_device_handle *dev, uint8_t type,
  uint8_t request, uint16_t value, uint16_t index, unsigned char *data,
  uint16_t length, unsigned int timeout)
{
  (void) dev; (void) type; (void) request; (void) value; (void) index;
  (void) data; (void) length; (void) timeout;
  return LIBUSB_ERROR_NOT_SUPPORTED;
}
int LIBUSB_CALL libusb_interrupt_transfer (libusb_device_handle *dev,
  unsigned char endpoint, unsigned char *data, int length, int *transferred,
  unsigned int timeout)
{
  (void) dev; (void) endpoint; (void) data; (void) length; (void) transferred;
  (void) timeout;
  return LIBUSB_ERROR_NOT_SUPPORTED;
}
