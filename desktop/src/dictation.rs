//! Default Windows recording device. A single bounded buffer lives in RAM.
//! The user must explicitly request transcription before any samples leave it.
use std::{mem, ptr, time::Instant};
use windows_sys::Win32::Media::Audio::*;

const RATE: usize = 16_000;
const HEADER: u32 = size_of::<WAVEHDR>() as u32;
pub const LIMIT: u64 = 120;
const MIC_ERROR: &str = "无法录音，请检查麦克风连接和 Windows 麦克风权限。";

pub struct Session {
    pub owner: isize,
    pub ticket: i32,
    pub capture: Option<Capture>,
    pub audio: Option<Vec<u8>>,
    pub request: Option<tokio::task::AbortHandle>,
}

impl Drop for Session {
    fn drop(&mut self) {
        if let Some(handle) = self.request.take() {
            handle.abort();
        }
    }
}

pub struct Capture {
    device: HWAVEIN,
    header: Box<WAVEHDR>,
    samples: Vec<u8>,
    prepared: bool,
    pub start: Instant,
}

impl Capture {
    pub fn open() -> Result<Self, &'static str> {
        let format = WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_PCM as u16,
            nChannels: 1,
            nSamplesPerSec: RATE as u32,
            nAvgBytesPerSec: (RATE * 2) as u32,
            nBlockAlign: 2,
            wBitsPerSample: 16,
            cbSize: 0,
        };
        let mut samples = vec![0u8; RATE * 2 * LIMIT as usize];
        let header = Box::new(WAVEHDR {
            lpData: samples.as_mut_ptr(),
            dwBufferLength: samples.len() as u32,
            ..Default::default()
        });
        let mut device = ptr::null_mut();
        // The boxed header and sample allocation stay at fixed addresses until reset.
        unsafe {
            if waveInOpen(&mut device, WAVE_MAPPER, &format, 0, 0, 0) != 0 {
                return Err(MIC_ERROR);
            }
            let mut recording = Self {
                device,
                header,
                samples,
                prepared: false,
                start: Instant::now(),
            };
            if waveInPrepareHeader(device, &mut *recording.header, HEADER) != 0 {
                return Err(MIC_ERROR);
            }
            recording.prepared = true;
            if waveInAddBuffer(device, &mut *recording.header, HEADER) != 0
                || waveInStart(device) != 0
            {
                return Err(MIC_ERROR);
            }
            Ok(recording)
        }
    }

    fn release(&mut self) -> bool {
        if self.device.is_null() {
            return true;
        }
        // Reset synchronously returns all queued buffers. Do not free a live driver buffer.
        unsafe {
            let ok = waveInReset(self.device) == 0;
            if self.prepared && waveInUnprepareHeader(self.device, &mut *self.header, HEADER) != 0 {
                mem::forget(mem::take(&mut self.samples));
                mem::forget(mem::take(&mut self.header));
                self.device = ptr::null_mut();
                return false;
            }
            waveInClose(self.device);
            self.device = ptr::null_mut();
            ok
        }
    }

    pub fn finish(mut self) -> Result<Vec<u8>, &'static str> {
        if !self.release() {
            return Err(MIC_ERROR);
        }
        let n = self.header.dwBytesRecorded as usize;
        if n < RATE || n > self.samples.len() || !n.is_multiple_of(2) {
            return Err("录音太短，请至少说半秒后再转文字。");
        }
        Ok(wav(&self.samples[..n]))
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        self.release();
    }
}

fn wav(samples: &[u8]) -> Vec<u8> {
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
        let data = wav(&vec![42; RATE * 2 * LIMIT as usize]);
        assert_eq!(&data[..4], b"RIFF");
        assert_eq!(data.len(), 3_840_044);
        assert_eq!(&data[24..28], &16000_u32.to_le_bytes());
        assert_eq!(&data[40..44], &3_840_000_u32.to_le_bytes());
        assert_eq!(data[44], 42);
    }
}
