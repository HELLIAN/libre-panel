//! Which functions a loaded library of Windows calls, read from the table its loader filled in
//! (the import addresses of a PE file, as winnt.h and Microsoft's "PE Format" have them).

/// A library as it lies in memory.
struct Image {
    base: *const u8,
    len: usize,
}

impl Image {
    /// What lies `at` bytes from its start, where that is still inside.
    fn read<T: Copy>(&self, at: usize) -> Option<T> {
        let end = at.checked_add(std::mem::size_of::<T>())?;
        // SAFETY: inside the library, which its caller keeps loaded; of any alignment
        (end <= self.len).then(|| unsafe { self.base.add(at).cast::<T>().read_unaligned() })
    }

    fn number(&self, at: usize) -> Option<usize> {
        usize::try_from(self.read::<u32>(at)?).ok()
    }
}

/// Whether the library loaded at `base` has `address` among the functions it was given.
///
/// # Safety
/// `base` is a loaded library's start, and the library stays loaded meanwhile.
pub(crate) unsafe fn hold(base: *const u8, address: usize) -> bool {
    // (its headers lie in its first page; how long it is, they say)
    let headers = Image { base, len: 0x1000 };
    let find = || -> Option<bool> {
        let pe = headers.number(0x3c)?;
        if headers.read::<[u8; 4]>(pe)? != *b"PE\0\0" {
            return None;
        }
        let optional = pe.checked_add(24)?;
        let directories = match headers.read::<u16>(optional)? {
            0x20b => optional + 112,
            0x10b => optional + 96,
            _ => return None,
        };
        let image = Image {
            base,
            len: headers.number(optional + 56)?,
        };
        if headers.number(directories - 4)? < 2 {
            return Some(false);
        }
        let mut library = headers.number(directories + 8)?;
        if library == 0 {
            return Some(false);
        }
        // one entry of 20 bytes for each library it needs, the last one empty
        while image.number(library + 12)? != 0 {
            let mut function = image.number(library + 16)?;
            loop {
                match image.read::<usize>(function)? {
                    0 => break,
                    given if given == address => return Some(true),
                    _ => function += std::mem::size_of::<usize>(),
                }
            }
            library += 20;
        }
        Some(false)
    };
    find().unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A library of two others' functions, as it lies in memory.
    fn image() -> Vec<u8> {
        let mut image = vec![0u8; 0x3000];
        let mut put = |at: usize, bytes: &[u8]| image[at..at + bytes.len()].copy_from_slice(bytes);
        let wide = std::mem::size_of::<usize>() == 8;
        let directories = 0x80 + 24 + if wide { 112 } else { 96 };
        put(0x3c, &0x80u32.to_le_bytes());
        put(0x80, b"PE\0\0");
        put(0x98, &if wide { 0x20bu16 } else { 0x10b }.to_le_bytes());
        put(0x98 + 56, &0x3000u32.to_le_bytes());
        put(directories - 4, &16u32.to_le_bytes());
        put(directories + 8, &0x1000u32.to_le_bytes());
        for (entry, functions) in [(0x1000, 0x2000u32), (0x1014, 0x2100)] {
            put(entry + 12, &0x1800u32.to_le_bytes());
            put(entry + 16, &functions.to_le_bytes());
        }
        let size = std::mem::size_of::<usize>();
        for (at, function) in [
            (0x2000, 0x1111usize),
            (0x2000 + size, 0x2222),
            (0x2100, 0x3333),
        ] {
            put(at, &function.to_ne_bytes());
        }
        image
    }

    #[test]
    fn a_library_s_functions_are_found_in_each_of_those_it_needs() {
        let image = image();
        // SAFETY: an image of its own length, headers and all
        let holds = |address| unsafe { hold(image.as_ptr(), address) };
        assert!(holds(0x1111) && holds(0x2222) && holds(0x3333));
        assert!(!holds(0x4444) && !holds(0));
    }

    #[test]
    fn what_is_no_library_or_a_broken_one_holds_nothing() {
        let nothing = vec![0u8; 0x1000];
        // SAFETY: a page of nothing
        assert!(!unsafe { hold(nothing.as_ptr(), 0x1111) });
        let mut broken = image();
        // (its table begins behind its end)
        let directories = 0x98
            + if std::mem::size_of::<usize>() == 8 {
                112
            } else {
                96
            };
        broken[directories + 8..directories + 12].copy_from_slice(&0x2ff8u32.to_le_bytes());
        // SAFETY: an image of its own length
        assert!(!unsafe { hold(broken.as_ptr(), 0x1111) });
    }
}
