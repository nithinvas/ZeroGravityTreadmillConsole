# Pump firmware: what changed, and why

Four changes to `firmware/testing/ads131_new`, plus one on the console side that
the first of them depends on. Written on 10 November 2026 from rig measurements,
not from reading alone — every claim below has a number behind it.

Nothing here has been flashed or tested on hardware. It needs review before it
goes on a board, and the first run should be a weighted dummy.

**Build status.** Changes 1–4 compile clean — `Triac.c`, `application.c`,
`bmp280.c` and `bmp280_sensor.c` produced no errors and no new warnings.
Change 5 failed on first attempt and is fixed; see its section for what was
wrong and what still needs confirming on hardware. The whole thing has not been
linked or flashed.

## What was wrong

Three symptoms, all traced to the same place:

1. **The pump ran for 2–3 seconds after the board stopped sending data**, and ran
   indefinitely when the board did not recover.
2. **Pressure readings stopped permanently** and needed the USB lead pulled.
3. **4–5% of ADC samples lost**, 2,121 USB timeouts, 11 link reconnects.

### The pump could not be switched off

The triac fires from `EXTI15_8_IRQHandler`, which runs whatever the main loop is
doing. `g_triac_enabled` could only be changed by `Triac_ApplyPower()`, reachable
only from `Triac_Poll()` in the main loop. And `Triac_RequestPower()` had exactly
one caller — the host packet dispatcher.

So there was no path at all by which the board stopped the pump on its own:
`link_deactivate()` does not touch the triac, there was no watchdog, and there is
no over-pressure cut-out. The one thing still running when the main loop stalled
was the thing that fires the pump.

The 2–3 seconds measured on the rig is one second for the host to notice the
silence plus one to two for the board to become able to listen.

### A failed sensor read cost a second of main-loop time

`BMP280_I2C_TIMEOUT` was `200000` **spin iterations**, each costing five flag
reads plus an `I2C_CheckEvent` — roughly 125 ms. A single read waits several
times in sequence, so one failed read blocked the loop for about a second. That
loop also drains the ADC and services USB, which is the whole explanation for
symptom 3.

### A failure was permanent

On failure `bmp280_sensor_poll()` simply returned. `bmp280_sensor_ready` stayed
`true`, `bmp280_sensor_init()` was never called again, and nothing could clear a
latched `BUSY` or free a slave holding SDA low. The board had two states:
working, and silent until power was removed.

Measured escalation: gaps of 850 ms, then 1,150 ms, then 17,850 ms, then never.
One of those blackouts happened with the pump at 0%, so the bus is marginal on
its own — mains switching makes it worse but did not cause it.

### Not the pin configuration

An earlier draft claimed the I²C pins were wrong (`GPIO_Mode_AF_PP` where I²C
needs open-drain). **That was wrong.** WCH's own CH32X035 example uses `AF_PP`
and says in its header that *"during the I2C communication process, the pins are
open drain outputs"* — the peripheral drives them open-drain once the alternate
function is engaged. `AF_PP` is correct. Leave it alone.

For comparison: every wait in that WCH example is an unbounded `while(...)` with
no error checking, so this driver was already better than the reference. Do not
regress it toward the example.

## Change 1 — a dead-man switch in the zero-cross ISR

`firmware/Triac/src/Triac.c`, `firmware/Triac/inc/Triac.h`

The cut-out has to live in the same interrupt as the firing, because that is the
only code guaranteed to still be running. It counts mains half-cycles, which is
what the ISR already gets — 100 a second at 50 Hz.

```c
#define TRIAC_DEADMAN_HALFCYCLES   30   /* 300 ms at 50 Hz, 250 ms at 60 Hz */

static volatile uint8_t  g_deadman = 0;

void Triac_Keepalive(void)
{
    g_deadman = TRIAC_DEADMAN_HALFCYCLES;
}
```

`Triac_RequestPower()` now calls `Triac_Keepalive()`. In the ISR:

```c
if (g_triac_enabled)
{
    if (g_deadman == 0)
    {
        g_triac_enabled = 0;        /* stop firing */
    }
    else
    {
        uint16_t d = g_delay_us;
        g_deadman--;
        /* ...fire as before... */
    }
}
```

Expiry stops the pump but does **not** re-arm it. Only a fresh
`TRIAC_SET_POWER` can, through `Triac_Poll()` — a keepalive is not consent.

`SysTick` was not usable for this: `SYSTICK_Init_Config(UINT64_MAX)` makes it a
free-running timebase for `get_time_ms()`, not a periodic tick.

**This supersedes firmware request 1 for the stall case.** Cutting the triac in
`link_deactivate()` is still worth doing, but it would not have helped here —
`link_deactivate()` is itself reached from the main loop.

## Change 2 — any host packet counts as contact

`firmware/logic/src/application.c`

At the top of the dispatcher loop:

```c
Triac_Keepalive();
```

Refreshed on *any* packet, not only `TRIAC_SET_POWER`. The host has no reason to
resend a power it has not changed, and a pump that stopped every 300 ms unless
re-asked would be useless. A packet arriving also proves the main loop is running
to hear it, which is the other precondition.

## Change 3 — bound the I²C wait

`firmware/bmp280/inc/bmp280.h`

```c
#define BMP280_I2C_TIMEOUT    2000UL      /* was 200000UL */
```

A byte at 100 kHz takes about 90 µs and a whole read about 700 µs, so 2000
iterations (~1–2 ms) is still far more than any single event needs. This is the
change that stops a sensor glitch starving USB and the ADC.

## Change 4 — recover a stuck bus instead of dying on it

`firmware/bmp280/src/bmp280_sensor.c`

Five consecutive failures (about 250 ms at one read per 50 ms) trigger recovery.
The host only notices a gap after a second, so this has room to work without the
console ever being told.

```c
static void bmp280_bus_recover(void)
{
    I2C_Cmd(I2C1, DISABLE);
    I2C_DeInit(I2C1);

    /* SCL as a plain output to clock by hand; SDA released so the sensor can
       drive it and we can see it let go. */
    /* ...GPIO_Mode_Out_PP on PC19, GPIO_Mode_IPU on PC18... */

    for (i = 0U; i < 9U; i++)
    {
        GPIO_WriteBit(GPIOC, GPIO_Pin_19, Bit_SET);
        Delay_Us(5);
        GPIO_WriteBit(GPIOC, GPIO_Pin_19, Bit_RESET);
        Delay_Us(5);
    }

    (void)bmp280_sensor_init();   /* restores AF mode and reconfigures */
}
```

Nine clocks with SDA released walks a stalled slave to the end of whatever byte
it thought it was sending, and it lets go. That is the one repair the I²C
peripheral cannot do for us, because it will not drive SCL while it believes the
bus is busy.

`consecutive_failures` is reset on every success.

`bmp280_sensor_poll()` was also restructured, because the first version of this
change had a hole in it. `bmp280_sensor_init()` sets `bmp280_sensor_ready` false
and only restores it on success, and the old `poll()` returned immediately while
that was false — so a recovery that did not take would have been just as
permanent as the failure it was fixing. The ready check now sits after the
interval gate and retries the init instead of giving up:

```c
if (!bmp280_sensor_ready)
{
    (void)bmp280_sensor_init();
    return;
}
```

Re-initialising is cheap now that the waits are bounded. If the sensor is
genuinely not fitted, this costs one failed probe every 50 ms and nothing else.

## Change 5 — enable the IWDG

`firmware/main/src/main.c`

500 ms, reloaded at the top of the main loop. Only safe now that change 3 bounds
the worst loop pass to a millisecond or so; with the old timeout the board would
have reset in normal use.

A reset also stops the pump, since `g_triac_enabled` is statically zero at boot
and nothing re-arms it without a host command. That makes the watchdog the
recovery for any hang the dead-man cannot see.

**This one did not compile first time, and the fix is worth recording.** The
first version called `RCC_LSICmd(ENABLE)` and waited on `RCC_FLAG_LSIRDY`, which
is the STM32 pattern and wrong here:

```
error: 'RCC_FLAG_LSIRDY' undeclared; did you mean 'RCC_FLAG_HSIRDY'?
warning: implicit declaration of function 'RCC_LSICmd'
```

This part has no LSI. The CH32X035/X033 datasheet clocks the IWDG from
**HSI/1024** — about 46.875 kHz at a 48 MHz HSI — and HSI is already running
because the core is on it, so there is nothing to enable. That is exactly why
those two symbols are absent from the SPL.

```c
IWDG_WriteAccessCmd(IWDG_WriteAccess_Enable);
IWDG_SetPrescaler(IWDG_Prescaler_64);    /* 46875 / 64 = 732 Hz */
IWDG_SetReload(366);                     /* 366 / 732 Hz ~= 500 ms */
IWDG_ReloadCounter();
IWDG_Enable();
```

Two caveats for whoever reviews this:

* **The reference manual contradicts itself** on the IWDG clock — one fragment
  says LSI, another HSI/1024, and the clock tree should be the tiebreaker. The
  datasheet and the absent SPL symbols both point to HSI/1024.
* **Confirm the timing on hardware** by stalling the loop deliberately. Note
  which way an error lands: HSI cannot exceed 48 MHz, so a wrong assumption
  makes the window *longer* than 500 ms, never shorter — a weaker backstop
  rather than spurious resets of a healthy board.

Because the source is HSI rather than a separate oscillator, this watchdog
cannot catch a failure of the clock it is counting.

## Change 6 — the console heartbeat (already deployed)

`backend/treadmill/bws/controller.py`

Change 1 needs something to keep speaking. The control loop already ticks every
100 ms, so it re-asserts the current power every 200 ms while the pump runs:

```python
HEARTBEAT_S = 0.2
```

Three properties worth keeping:

- **Only while the pump is running.** A heartbeat for an idle pump would be a
  command to start one.
- **Not routed through `_command`.** It asserts a decision already made, so it
  must not bump `commands_sent` or revive a pump something has cut out.
- **After the cut-outs, never before.** The tick that decides to stop must not
  spend one last beat re-asserting the power it is stopping.

Covered by five tests in `backend/tests/test_bws.py`.

## Order to apply, and what each one buys

| | Change | Effect |
|---|---|---|
| 1 | Dead-man + keepalive (+ console heartbeat) | 2–3 s pump bursts become 300 ms; a permanent wedge means the pump is **off** |
| 2 | `BMP280_I2C_TIMEOUT` → 2000 | Ends the dropped samples, USB timeouts and link reconnects |
| 3 | Failure count + bus recovery | Ends the replugging; a glitch costs one reading, not a session |
| 4 | IWDG | Backstop for anything the above misses |

Changes 1 and 2 are the ones that matter for safety and for getting a
calibration through. 3 is what stops you walking to the machine.

## Still open, not addressed here

- **`TRIAC_SET_POWER` is never acknowledged.** The console cannot tell a pump
  that ignored an order from one that never received it, except by watching the
  pressure. Request 10: either an ack, or the current triac percentage in an
  existing outbound packet — the second is better, because it also catches a
  triac still firing after a reset.
- **No firmware pressure ceiling.** Request 2, unchanged.
- **Check for pull-up resistors on SDA/SCL** (4.7 kΩ). Not implicated now that
  `AF_PP` is cleared, but a marginal bus has to come from somewhere, and the
  measured escalation says this one is marginal.
- **Two pre-existing implicit declarations in the same build**, neither of them
  from these changes, both cheap to fix and both real:
  `ext_adc.c:60` calls `Delay_Us()` with no declaration in scope (it needs
  `#include "debug.h"`, which is what `bmp280_sensor.c` now does), and
  `dll.c:83,93` call `generate_crc_table()` and `update_crc()`, which are
  defined in `main.c` with no header declaring them. An implicit declaration
  makes the compiler assume `int f()`; it happens to work here, but it is one
  signature change or one LTO build away from not working.
- **Whether the board also browns out** when the pump switches. A reset ends a
  pump burst just as an unstalled loop does, and both produce a USB disconnect
  followed by re-enumeration a second or two later. Note the time of the next
  burst and compare against `dmesg` and the link segment number.
