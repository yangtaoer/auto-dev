//! Bounded, in-memory mono PCM capture. Only completed WinMM buffers are read.
use std::{cell::UnsafeCell, mem, ptr, time::Instant};
use tokio::sync::mpsc::UnboundedSender;
use windows_sys::Win32::Media::Audio::*;

const RATE: usize = 16_000;
const HEADER: u32 = size_of::<WAVEHDR>() as u32;
pub const LIMIT: u64 = 120;
const CAPACITY: usize = RATE * 2 * LIMIT as usize;
const FRAME: usize = RATE * 2 / 10;
const MIC_ERROR: &str = "无法录音，请检查麦克风连接和 Windows 麦克风权限。";

pub struct Session {
    pub owner: isize,
    pub ticket: i32,
    pub capture: Option<Capture>,
    pub request: tokio::task::AbortHandle,
}

impl Drop for Session {
    fn drop(&mut self) {
        self.request.abort();
    }
}

struct Buffer {
    header: Box<UnsafeCell<WAVEHDR>>,
    samples: Vec<u8>,
}

impl Buffer {
    fn new() -> Self {
        let mut samples = vec![0; FRAME];
        let header = Box::new(UnsafeCell::new(WAVEHDR {
            lpData: samples.as_mut_ptr(),
            dwBufferLength: FRAME as u32,
            ..Default::default()
        }));
        Self { header, samples }
    }
}

pub struct Capture {
    device: HWAVEIN,
    buffers: Vec<Buffer>,
    next: usize,
    sent: usize,
    tx: UnboundedSender<Vec<u8>>,
    pub start: Instant,
}

impl Capture {
    pub fn open(tx: UnboundedSender<Vec<u8>>) -> Result<Self, &'static str> {
        let format = WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_PCM as u16,
            nChannels: 1,
            nSamplesPerSec: RATE as u32,
            nAvgBytesPerSec: (RATE * 2) as u32,
            nBlockAlign: 2,
            wBitsPerSample: 16,
            cbSize: 0,
        };
        let mut device = ptr::null_mut();
        // Each header and backing allocation remain stable until unprepared.
        unsafe {
            if waveInOpen(&mut device, WAVE_MAPPER, &format, 0, 0, 0) != 0 {
                return Err(MIC_ERROR);
            }
            let mut rec = Self {
                device,
                buffers: Vec::new(),
                next: 0,
                sent: 0,
                tx,
                start: Instant::now(),
            };
            for _ in 0..24 {
                let buffer = Buffer::new();
                let header = buffer.header.get();
                if waveInPrepareHeader(device, header, HEADER) != 0 {
                    return Err(MIC_ERROR);
                }
                rec.buffers.push(buffer);
                if waveInAddBuffer(device, header, HEADER) != 0 {
                    return Err(MIC_ERROR);
                }
            }
            if waveInStart(device) != 0 {
                return Err(MIC_ERROR);
            }
            rec.start = Instant::now();
            Ok(rec)
        }
    }

    fn drain(&mut self, requeue: bool) -> Result<(), &'static str> {
        for _ in 0..self.buffers.len() {
            let buf = &self.buffers[self.next];
            // The driver owns the PCM until it sets WHDR_DONE. WAVEHDR is packed.
            let header = buf.header.get();
            let result = unsafe { ptr::read_volatile(header) };
            if result.dwFlags & WHDR_DONE == 0 {
                break;
            }
            let n = result.dwBytesRecorded as usize;
            if n > FRAME || !n.is_multiple_of(2) {
                return Err(MIC_ERROR);
            }
            let take = n.min(CAPACITY - self.sent);
            if take > 0 {
                self.tx
                    .send(buf.samples[..take].to_vec())
                    .map_err(|_| "语音连接已关闭。")?;
                self.sent += take;
            }
            self.next = (self.next + 1) % self.buffers.len();
            if self.sent == CAPACITY {
                break;
            }
            if requeue {
                unsafe {
                    (*header).dwBytesRecorded = 0;
                    if waveInAddBuffer(self.device, header, HEADER) != 0 {
                        return Err(MIC_ERROR);
                    }
                }
            }
        }
        Ok(())
    }

    pub fn pump(&mut self) -> Result<bool, &'static str> {
        self.drain(true)?;
        Ok(self.sent == CAPACITY || self.start.elapsed().as_secs() >= LIMIT)
    }

    pub fn finish(mut self) -> Result<(), &'static str> {
        if unsafe { waveInReset(self.device) } != 0 {
            return Err(MIC_ERROR);
        }
        self.drain(false)?;
        if self.sent < RATE {
            return Err("录音太短，请至少说半秒。");
        }
        // Dropping the last sender tells the network task to finalize after the tail.
        Ok(())
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        if self.device.is_null() {
            return;
        }
        unsafe {
            waveInReset(self.device);
            for buffer in self.buffers.drain(..) {
                if waveInUnprepareHeader(self.device, buffer.header.get(), HEADER) != 0 {
                    // A driver still holding the buffer must never see freed memory.
                    mem::forget(buffer);
                }
            }
            waveInClose(self.device);
        }
    }
}

pub fn wav(samples: &[u8]) -> Vec<u8> {
    let mut data = Vec::with_capacity(samples.len() + 44);
    data.extend(b"RIFF");
    data.extend((samples.len() as u32 + 36).to_le_bytes());
    data.extend(b"WAVEfmt \x10\0\0\0\x01\0\x01\0");
    data.extend((RATE as u32).to_le_bytes());
    data.extend((RATE as u32 * 2).to_le_bytes());
    data.extend(b"\x02\0\x10\0data");
    data.extend((samples.len() as u32).to_le_bytes());
    data.extend(samples);
    data
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn voice_input_is_bounded_pcm() {
        let data = wav(&vec![42; CAPACITY]);
        assert_eq!(&data[..4], b"RIFF");
        assert_eq!(data.len(), 3_840_044);
        assert_eq!(&data[24..28], &16000_u32.to_le_bytes());
        assert_eq!(&data[40..44], &3_840_000_u32.to_le_bytes());
        assert_eq!(data[44], 42);
    }
    #[test]
    fn only_finished_frames_are_emitted_in_order_including_short_tail() {
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        let mut rec = Capture {
            device: ptr::null_mut(),
            buffers: vec![Buffer::new(), Buffer::new(), Buffer::new()],
            next: 2,
            sent: 0,
            tx,
            start: Instant::now(),
        };
        for (i, count) in [(2, FRAME), (0, 126)] {
            let b = &mut rec.buffers[i];
            b.samples.fill(i as u8);
            unsafe {
                (*b.header.get()).dwFlags = WHDR_DONE;
                (*b.header.get()).dwBytesRecorded = count as u32;
            }
        }
        rec.drain(false).unwrap();
        assert_eq!(rx.try_recv().unwrap(), vec![2; FRAME]);
        assert_eq!(rx.try_recv().unwrap(), vec![0; 126]);
        assert!(rx.try_recv().is_err());
        rec.buffers.clear();
    }
}
