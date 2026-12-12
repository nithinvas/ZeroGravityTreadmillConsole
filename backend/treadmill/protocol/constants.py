"""Facts about the load-cell board's USB stream.

Sources: the firmware image's USB descriptors (VID/PID, interface 1, EP 0x82) and
the firmware source (`main.c` packs four ADS131M04 channels per nDRDY event, four
events per 64-byte transfer, as little-endian int32).

There are now two firmwares, and they do not speak the same protocol. See
`Protocol` below and `docs/firmware-compatibility.md`.
"""

from enum import StrEnum

USB_VENDOR_ID = 0x413D
USB_PRODUCT_ID = 0x2107
USB_DATA_INTERFACE = 1
USB_DATA_ENDPOINT = 0x82
#: Bulk OUT on the same interface. Under `Protocol.RAW` the board relays whatever
#: arrives here to the height controller's UART, which is how belt height is
#: driven. Under `Protocol.LINK` it is the link layer's input instead, so height
#: commands have nowhere to go and the acknowledgements we owe the board go here.
USB_COMMAND_ENDPOINT = 0x02


class Protocol(StrEnum):
    """Which firmware is on the board.

    `RAW` is what the bench board has run since the start: a bare 64-byte
    transfer of sixteen little-endian int32s, four samples of four channels, no
    header and no checksum, streamed unprompted.

    `LINK` is the CH32X035 firmware the firmware team sent in September 2026. It
    wraps every transfer in a reliable windowed link layer, carries three samples
    and a device timestamp per packet, and sends no data at all until the host
    acknowledges it. `treadmill.protocol.link` is the host end.
    """

    RAW = "raw"
    LINK = "link"


DEFAULT_PROTOCOL = Protocol.RAW

PACKET_SIZE = 64
CHANNELS = 4
SAMPLES_PER_PACKET = 4
BYTES_PER_VALUE = 4

# ADS131M04 in 24-bit word mode, sign-extended to int32 by the firmware.
ADC_MIN = -(1 << 23)
ADC_MAX = (1 << 23) - 1

# Physical corner of each ADC channel. Carried over from the old firmware and not
# yet confirmed against the wiring: press one corner at a time to check.
CHANNEL_NAMES = ("TL", "TR", "BR", "BL")

# The load cells run at 976.5625 Sa/s: OSR 4096 against this board's 8.000 MHz
# ADC clock, three samples to a packet. The firmware team confirmed ~945 Sa/s
# (345 packets/s including pressure) on 10 December 2026.
#
# This number is not only a guess for timing. With the link firmware the
# console *sends* it to the board (ADC_SET_SAMPLE_RATE) on every connect, so it
# decides the rate the ADC actually runs at. From 27 November until 10 December
# it said 244.14 (OSR 16384), which quietly held the board at a quarter of the
# rate its firmware was set to. Change it only together with the firmware.
DEFAULT_NOMINAL_RATE_HZ = 976.5625
