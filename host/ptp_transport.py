"""Select a native host transport; imports never access a device."""
import os
import sys
from ptp_contract import check_profile


def open_native_transport(profile='auto',*,serial=None,device_index=None,
                          timeout_ms=5000,detach_kernel_driver=False):
    check_profile(profile)
    if sys.platform=='win32':
        from ptp_wpd import WpdPtp
        from ptp_contract import nikon_interface
        wpd_nikon=[p for p in _wpd_interface_paths() if nikon_interface(p)]
        if wpd_nikon:
            return WpdPtp(profile=profile,serial=serial,device_index=device_index)
        # A libwdi WinUSB driver binding removes the WPD/MTP stack, so WPD then
        # enumerates zero Nikon interfaces; fall back to the WinUSB transport.
        from ptp_winusb import WinUsbPtp
        return WinUsbPtp(timeout_ms=timeout_ms,profile=profile,serial=serial,device_index=device_index)
    if sys.platform.startswith('linux') or sys.platform=='darwin':
        from ptp_usb import UsbPtp
        return UsbPtp(timeout_ms=timeout_ms,profile=profile,serial=serial,
                      device_index=device_index,detach_kernel_driver=detach_kernel_driver)
    raise RuntimeError('Fenestra PTP hosts supported: Windows WPD, Linux or macOS PyUSB/libusb')


def _wpd_interface_paths():
    """List WPD device interface paths without opening a device (Windows only)."""
    import ctypes as c
    from ptp_wpd import WpdPtp
    probe=WpdPtp()
    com=probe.com
    cfg=c.WinDLL('CfgMgr32.dll');guid=com.GUID('{6AC27878-A6FA-4155-BA85-F98F491D4F33}')
    cfg.CM_Get_Device_Interface_List_SizeW.argtypes=[c.POINTER(c.c_ulong),c.POINTER(com.GUID),c.c_wchar_p,c.c_ulong]
    cfg.CM_Get_Device_Interface_ListW.argtypes=[c.POINTER(com.GUID),c.c_wchar_p,c.c_wchar_p,c.c_ulong,c.c_ulong]
    size=c.c_ulong()
    if cfg.CM_Get_Device_Interface_List_SizeW(c.byref(size),c.byref(guid),None,0):
        raise RuntimeError('WPD enumeration failed')
    text=c.create_unicode_buffer(size.value)
    if cfg.CM_Get_Device_Interface_ListW(c.byref(guid),None,text,size.value,0):
        raise RuntimeError('WPD enumeration failed')
    return [x for x in text[:].split('\0') if x]


def transport_options(*,serial=None,device_index=None,timeout_ms=None,detach_kernel_driver=None):
    profile=check_profile(os.environ.get('FENESTRA_PTP_PROFILE','auto'))
    if serial is None:
        serial=os.environ.get('FENESTRA_PTP_SERIAL') or None
    if device_index is None and os.environ.get('FENESTRA_PTP_DEVICE_INDEX'):
        device_index=int(os.environ['FENESTRA_PTP_DEVICE_INDEX'])
    if timeout_ms is None:
        timeout_ms=int(os.environ.get('FENESTRA_PTP_TIMEOUT_MS','5000'))
    if detach_kernel_driver is None:
        detach_kernel_driver=os.environ.get('FENESTRA_PTP_DETACH_KERNEL')=='1'
    return dict(profile=profile,serial=serial,device_index=device_index,
                timeout_ms=timeout_ms,detach_kernel_driver=detach_kernel_driver)


def open_transport(*,serial=None,device_index=None,timeout_ms=None,detach_kernel_driver=None):
    config=os.environ.get('FENESTRA_PTP_PROCESS_CONFIG')
    if config:
        profile=check_profile(os.environ.get('FENESTRA_PTP_PROFILE','auto'))
        from ptp_process import ProcessPtp
        return ProcessPtp.from_config(config,profile)
    options=transport_options(serial=serial,device_index=device_index,
                              timeout_ms=timeout_ms,detach_kernel_driver=detach_kernel_driver)
    return open_native_transport(**options)
