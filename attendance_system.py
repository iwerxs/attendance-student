#!/usr/bin/env python3
"""
Electronic Attendance System - RFID reader front-end
-------------------------------------------------------
Reader   : ACR122U-A9 (PC/SC, via pcscd + pyscard)
OS       : Debian 13 (stable)

Data flow: card tap -> UID read via APDU -> attendance_core.process_tap()
which does the personnel lookup / attendance.csv read-write. The result
is then signalled back to the person AT THE READER purely via the
ACR122U's own bi-color LED (green = accepted, red = not accepted).
No extra beeps are added by this code - the reader's own built-in
detection beep is the only sound, unchanged.

See attendance_core.py for the actual business logic (kept separate so
it can be unit tested without needing the physical reader attached).
"""

import time

from smartcard.CardMonitoring import CardMonitor, CardObserver
from smartcard.util import toHexString
from smartcard.Exceptions import CardConnectionException

import attendance_core as core

# APDU to read the UID of the card in the field (works on ACR122U / most
# PC/SC contactless readers operating in PICC "get data" mode)
GET_UID_APDU = [0xFF, 0xCA, 0x00, 0x00, 0x00]

# --------------------------------------------------------------------------
# ACR122U Bi-Color LED control (LED only - no buzzer)
# --------------------------------------------------------------------------
# Pseudo-APDU format (ACS ACR122U API v2.02, section 6.2):
#   FF 00 40 <LedControl> 04 <T1> <T2> <NumRepetition> <LinkToBuzzer>
# Using T1=T2=NumRepetition=LinkToBuzzer=0 gives an immediate, solid
# (non-blinking) colour change with the buzzer left untouched.
#
# LedControl bits used here:
#   bit0 Final Red state   bit1 Final Green state
#   bit2 Red state mask (1=apply)   bit3 Green state mask (1=apply)

LED_GREEN = [0xFF, 0x00, 0x40, 0x0E, 0x04, 0x00, 0x00, 0x00, 0x00]  # accepted
LED_RED = [0xFF, 0x00, 0x40, 0x0D, 0x04, 0x00, 0x00, 0x00, 0x00]  # not accepted

# attendance_core.process_tap() status -> LED colour
STATUS_TO_LED = {
    "clocked_in": LED_GREEN,
    "clocked_out": LED_GREEN,
    "blocked": LED_RED,
    "unregistered": LED_RED,
}


def set_led(connection, status):
    """Switch the reader's LED to green (accepted) or red (not accepted).
    No buzzer command is sent - only the reader's own automatic
    detection beep sounds, exactly as it does out of the box."""
    apdu = STATUS_TO_LED.get(status)
    if apdu is None:
        return
    try:
        connection.transmit(apdu)
    except CardConnectionException:
        # Card may have already been pulled away before the LED command
        # could be sent - not fatal, just skip it.
        pass


class TapObserver(CardObserver):
    """Fires core.process_tap() every time a card is presented to the reader,
    then sets the LED colour on that same connection."""

    def update(self, observable, actions):
        added, _removed = actions
        for card in added:
            try:
                connection = card.createConnection()
                connection.connect()
                data, sw1, sw2 = connection.transmit(GET_UID_APDU)
                if sw1 != 0x90:
                    print(f"Could not read card UID (status "
                          f"{sw1:02X}{sw2:02X})")
                    continue

                uid = toHexString(data).replace(" ", "")
                status, _msg = core.process_tap(uid)
                set_led(connection, status)

            except CardConnectionException as exc:
                print(f"Card connection error: {exc}")
            except Exception as exc:  # noqa: BLE001 - keep the app alive
                print(f"Error processing tap: {exc}")


def main():
    print("Electronic Attendance System")
    print(f"Personnel file : {core.PERSONNEL_FILE}")
    print(f"Attendance log : {core.ATTENDANCE_FILE}")
    print("Waiting for ID card taps... (Ctrl+C to quit)\n")

    core.load_personnel()          # validates the file exists / is readable
    core.ensure_attendance_file()

    monitor = CardMonitor()
    observer = TapObserver()
    monitor.addObserver(observer)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        monitor.deleteObserver(observer)


if __name__ == "__main__":
    main()
