//! Native Windows open/save file dialogs (comdlg32), owned by the main window.

use std::ffi::{c_void, OsString};
use std::os::windows::ffi::OsStringExt;
use std::path::PathBuf;

use windows_sys::Win32::UI::Controls::Dialogs::{
    GetOpenFileNameW, GetSaveFileNameW, OFN_EXPLORER, OFN_FILEMUSTEXIST, OFN_NOCHANGEDIR, OFN_OVERWRITEPROMPT,
    OFN_PATHMUSTEXIST, OPENFILENAMEW,
};

pub const PROJECT_FILTER: &str = "ChemStudio project (*.chemproj)\0*.chemproj\0\0";
pub const IMAGE_FILTER: &str = "Vector SVG, for PowerPoint (*.svg)\0*.svg\0Vector PDF (*.pdf)\0*.pdf\0PNG, 600 ppi (*.png)\0*.png\0\0";
pub const IMPORT_FILTER: &str = "Structures and reactions (*.sdf;*.sd;*.mol;*.smi;*.smiles;*.ket;*.cdxml;*.cdx;*.inchi;*.txt;*.rxn;*.rsmi)\0\
    *.sdf;*.sd;*.mol;*.smi;*.smiles;*.ket;*.cdxml;*.cdx;*.inchi;*.txt;*.rxn;*.rsmi\0All files (*.*)\0*.*\0\0";

/// Show the dialog; `None` when the user cancels. `filter` uses the
/// "label\0pattern\0...\0\0" form; `default_ext` is appended to bare save names.
pub fn pick(owner: *mut c_void, save: bool, filter: &str, default_ext: &str) -> Option<PathBuf> {
    let filter: Vec<u16> = filter.encode_utf16().collect();
    let default_ext: Vec<u16> = default_ext.encode_utf16().chain([0]).collect();
    let mut file = vec![0u16; 32_768];
    // SAFETY: OPENFILENAMEW is plain data; zero is valid for every unused field.
    let mut ofn: OPENFILENAMEW = unsafe { std::mem::zeroed() };
    ofn.lStructSize = std::mem::size_of::<OPENFILENAMEW>() as u32;
    ofn.hwndOwner = owner;
    ofn.lpstrFilter = filter.as_ptr();
    ofn.lpstrFile = file.as_mut_ptr();
    ofn.nMaxFile = file.len() as u32;
    ofn.lpstrDefExt = default_ext.as_ptr();
    ofn.Flags = OFN_EXPLORER | OFN_NOCHANGEDIR | OFN_PATHMUSTEXIST | if save { OFN_OVERWRITEPROMPT } else { OFN_FILEMUSTEXIST };
    // SAFETY: every pointer in `ofn` refers to a buffer that outlives the call.
    let ok = unsafe { if save { GetSaveFileNameW(&mut ofn) } else { GetOpenFileNameW(&mut ofn) } };
    if ok == 0 {
        return None;
    }
    let len = file.iter().position(|&c| c == 0).unwrap_or(file.len());
    Some(PathBuf::from(OsString::from_wide(&file[..len])))
}
