//! Windows: the Host and everything it starts are in one job object (U17a).
//!
//! The job ends all of its processes when its last handle is closed. We never
//! close ours, so the system does it when this program ends, also when it is
//! killed or crashes: no engine, command, preview server or browser of ours is
//! left behind, also none whose parent has ended already. On Linux the
//! Host sees its stdin end and stops what it started, see pocket_harness/host/pipe.py.
//!
//! Only the Host goes in: links, folders and a terminal that the user opens from
//! here are theirs, and stay when Pocket Harness ends. No limits on CPU or memory:
//! builds and tests need them. Plain system calls, no crate for it.

use std::process::Child;

#[cfg(windows)]
mod system {
    use std::ffi::c_void;

    pub type Handle = *mut c_void;
    pub const KILL_ON_JOB_CLOSE: u32 = 0x2000;
    pub const EXTENDED_LIMIT_INFORMATION: i32 = 9;

    #[repr(C)]
    #[derive(Default)]
    pub struct BasicLimits {
        pub per_process_user_time_limit: i64,
        pub per_job_user_time_limit: i64,
        pub limit_flags: u32,
        pub minimum_working_set_size: usize,
        pub maximum_working_set_size: usize,
        pub active_process_limit: u32,
        pub affinity: usize,
        pub priority_class: u32,
        pub scheduling_class: u32,
    }

    /// JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    #[repr(C)]
    #[derive(Default)]
    pub struct Limits {
        pub basic: BasicLimits,
        pub io_counters: [u64; 6],
        pub process_memory_limit: usize,
        pub job_memory_limit: usize,
        pub peak_process_memory_used: usize,
        pub peak_job_memory_used: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        pub fn CreateJobObjectW(attributes: *const c_void, name: *const u16) -> Handle;
        pub fn SetInformationJobObject(job: Handle, class: i32, information: *const c_void, length: u32) -> i32;
        pub fn AssignProcessToJobObject(job: Handle, process: Handle) -> i32;
    }
}

/// Put a process that was just started into the job. Without one (the system
/// refuses) it runs as before, and the Host still ends with its stdin.
#[cfg(windows)]
pub fn hold(child: &Child) -> Result<(), String> {
    use std::os::windows::io::AsRawHandle;
    use std::sync::OnceLock;

    static JOB: OnceLock<usize> = OnceLock::new(); // a handle, kept open as long as we run
    let job = *JOB.get_or_init(|| unsafe {
        let job = system::CreateJobObjectW(std::ptr::null(), std::ptr::null());
        if job.is_null() {
            return 0;
        }
        let limits = system::Limits {
            basic: system::BasicLimits { limit_flags: system::KILL_ON_JOB_CLOSE, ..Default::default() },
            ..Default::default()
        };
        let size = std::mem::size_of::<system::Limits>() as u32;
        let set =
            system::SetInformationJobObject(job, system::EXTENDED_LIMIT_INFORMATION, std::ptr::from_ref(&limits).cast(), size);
        if set == 0 {
            return 0;
        }
        job as usize
    });
    if job == 0 {
        return Err("cannot make a job object".into());
    }
    match unsafe { system::AssignProcessToJobObject(job as system::Handle, child.as_raw_handle()) } {
        0 => Err(format!("cannot put the host into the job object: {}", std::io::Error::last_os_error())),
        _ => Ok(()),
    }
}

#[cfg(not(windows))]
pub fn hold(_child: &Child) -> Result<(), String> {
    Ok(())
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;

    /// JOBOBJECT_EXTENDED_LIMIT_INFORMATION, as the system has it. A wrong size and it refuses the limit.
    #[test]
    fn the_limits_have_the_size_of_the_system() {
        assert_eq!(std::mem::size_of::<system::Limits>(), if cfg!(target_pointer_width = "64") { 144 } else { 112 });
    }
}
