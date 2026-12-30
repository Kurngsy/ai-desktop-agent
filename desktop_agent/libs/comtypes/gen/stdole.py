from enum import IntFlag

import comtypes.gen._00020430_0000_0000_C000_000000000046_0_2_0 as __wrapper_module__
from comtypes.gen._00020430_0000_0000_C000_000000000046_0_2_0 import (
    OLE_YSIZE_HIMETRIC, OLE_COLOR, EXCEPINFO, OLE_XPOS_PIXELS,
    OLE_XPOS_CONTAINER, OLE_YPOS_CONTAINER, DISPPROPERTY,
    IFontEventsDisp, CoClass, VgaColor, OLE_XSIZE_PIXELS, OLE_HANDLE,
    OLE_XPOS_HIMETRIC, Checked, StdFont, FONTITALIC, IPicture,
    FONTUNDERSCORE, _lcid, Gray, OLE_XSIZE_CONTAINER, Font, FONTBOLD,
    OLE_ENABLEDEFAULTBOOL, OLE_CANCELBOOL, OLE_YPOS_PIXELS,
    IEnumVARIANT, OLE_YPOS_HIMETRIC, COMMETHOD, dispid, Unchecked,
    FontEvents, IUnknown, HRESULT, Color, DISPMETHOD, VARIANT_BOOL,
    typelib_path, Library, Default, OLE_OPTEXCLUSIVE, GUID, IFontDisp,
    Picture, OLE_YSIZE_CONTAINER, OLE_YSIZE_PIXELS, FONTNAME, BSTR,
    IFont, OLE_XSIZE_HIMETRIC, FONTSIZE, Monochrome, StdPicture,
    IDispatch, IPictureDisp, DISPPARAMS, FONTSTRIKETHROUGH,
    _check_version
)


class OLE_TRISTATE(IntFlag):
    Unchecked = 0
    Checked = 1
    Gray = 2


class LoadPictureConstants(IntFlag):
    Default = 0
    Monochrome = 1
    VgaColor = 2
    Color = 4


__all__ = [
    'OLE_YSIZE_HIMETRIC', 'OLE_COLOR', 'Unchecked', 'OLE_XPOS_PIXELS',
    'FontEvents', 'OLE_XPOS_CONTAINER', 'OLE_YPOS_CONTAINER', 'Color',
    'IFontEventsDisp', 'typelib_path', 'OLE_TRISTATE', 'Library',
    'Default', 'VgaColor', 'OLE_XSIZE_PIXELS', 'OLE_HANDLE',
    'OLE_XPOS_HIMETRIC', 'Checked', 'StdFont', 'OLE_OPTEXCLUSIVE',
    'FONTITALIC', 'IFontDisp', 'IPicture', 'LoadPictureConstants',
    'Picture', 'FONTUNDERSCORE', 'OLE_YSIZE_CONTAINER',
    'OLE_YSIZE_PIXELS', 'Gray', 'FONTNAME', 'OLE_XSIZE_CONTAINER',
    'FONTSTRIKETHROUGH', 'Font', 'IFont', 'OLE_XSIZE_HIMETRIC',
    'FONTBOLD', 'OLE_ENABLEDEFAULTBOOL', 'FONTSIZE', 'OLE_CANCELBOOL',
    'StdPicture', 'IPictureDisp', 'OLE_YPOS_PIXELS', 'Monochrome',
    'OLE_YPOS_HIMETRIC'
]

