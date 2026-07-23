package com.aipet.wear.audio

import java.io.File
import java.io.RandomAccessFile

/**
 * Minimal 16-bit PCM mono WAV writer — used to dump a captured utterance to
 * disk so mic capture can be verified (via `adb pull`) independently of the
 * WebSocket client, which doesn't exist yet (OPE-196).
 */
object WavWriter {
    fun write(file: File, pcm16: ByteArray, sampleRate: Int) {
        RandomAccessFile(file, "rw").use { raf ->
            raf.setLength(0)
            val dataSize = pcm16.size
            val byteRate = sampleRate * 2 // mono, 16-bit
            raf.writeBytes("RIFF")
            raf.writeIntLE(36 + dataSize)
            raf.writeBytes("WAVE")
            raf.writeBytes("fmt ")
            raf.writeIntLE(16) // PCM fmt chunk size
            raf.writeShortLE(1) // audio format = PCM
            raf.writeShortLE(1) // channels = mono
            raf.writeIntLE(sampleRate)
            raf.writeIntLE(byteRate)
            raf.writeShortLE(2) // block align (channels * bytesPerSample)
            raf.writeShortLE(16) // bits per sample
            raf.writeBytes("data")
            raf.writeIntLE(dataSize)
            raf.write(pcm16)
        }
    }

    private fun RandomAccessFile.writeIntLE(value: Int) {
        write(value and 0xFF)
        write((value shr 8) and 0xFF)
        write((value shr 16) and 0xFF)
        write((value shr 24) and 0xFF)
    }

    private fun RandomAccessFile.writeShortLE(value: Int) {
        write(value and 0xFF)
        write((value shr 8) and 0xFF)
    }
}
