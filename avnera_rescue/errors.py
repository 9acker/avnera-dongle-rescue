class RescueError(Exception):
    """Base class for all errors this tool reports to the user."""


class DeviceNotFound(RescueError):
    pass


class DeviceHung(RescueError):
    """The bootloader stopped answering. It does not recover by itself: unplug and replug."""


class DeviceGone(RescueError):
    """The device disappeared (unplugged or re-enumerated)."""


class VerifyError(RescueError):
    pass


class SafetyError(RescueError):
    """A safety rule refused an operation."""


class UserAbort(RescueError):
    pass
