"""
J.A.R.V.I.S. 2.0 Audio Volume Tool
Provides precision master audio adjustments and hardware mute control via pycaw.
"""
import logging
from typing import Optional
from pycaw.pycaw import AudioUtilities
from jarvis.schemas.volume import VolumeControlSchema
from jarvis.core.tool_registry import registry

logger = logging.getLogger("jarvis.tools.volume")


def _get_volume_endpoint():
    devices = AudioUtilities.GetSpeakers()
    if hasattr(devices, "EndpointVolume"):
        return devices.EndpointVolume
    # Fallback for older pycaw
    from ctypes import cast, POINTER
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import IAudioEndpointVolume
    interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(interface, POINTER(IAudioEndpointVolume))


@registry.register(name="control_volume", schema_cls=VolumeControlSchema)
async def handle_volume_control(params: VolumeControlSchema) -> str:
    """Executes volume control actions: set, up, down, mute, unmute."""
    action = params.action
    target_level = params.level

    try:
        vol = _get_volume_endpoint()
        if action == "mute":
            vol.SetMute(1, None)
            logger.info("Volume muted.")
            return "Workstation audio muted, sir."

        elif action == "unmute":
            vol.SetMute(0, None)
            logger.info("Volume unmuted.")
            return "Workstation audio unmuted, sir."

        # If adjusting volume, ensure unmuted
        try:
            if vol.GetMute():
                vol.SetMute(0, None)
        except Exception:
            pass

        current_scalar = vol.GetMasterVolumeLevelScalar()
        current_percent = int(round(current_scalar * 100))

        if action == "set":
            if target_level is None:
                return "Please specify a volume level between 0 and 100, sir."
            new_scalar = max(0.0, min(1.0, target_level / 100.0))
            vol.SetMasterVolumeLevelScalar(new_scalar, None)
            logger.info(f"Volume set to {target_level}%.")
            return f"Master volume adjusted to {target_level}%, sir."

        elif action == "up":
            step = 0.10
            new_scalar = min(1.0, current_scalar + step)
            vol.SetMasterVolumeLevelScalar(new_scalar, None)
            new_percent = int(round(new_scalar * 100))
            logger.info(f"Volume increased to {new_percent}%.")
            return f"Increased master volume to {new_percent}%, sir."

        elif action == "down":
            step = 0.10
            new_scalar = max(0.0, current_scalar - step)
            vol.SetMasterVolumeLevelScalar(new_scalar, None)
            new_percent = int(round(new_scalar * 100))
            logger.info(f"Volume decreased to {new_percent}%.")
            return f"Decreased master volume to {new_percent}%, sir."

        else:
            return f"Volume control action '{action}' is unrecognized, sir."

    except Exception as e:
        logger.error(f"Volume control failed: {e}")
        return f"Unable to adjust volume: {str(e)}"
