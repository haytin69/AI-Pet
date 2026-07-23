package com.aipet.wear.audio

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import kotlinx.coroutines.delay

/**
 * OPE-198: streaming PCM16 playback via `AudioTrack` in `MODE_STREAM`.
 *
 * Created fresh per reply (sample rate comes from the server, which may
 * change if the TTS model changes later). [write] pushes each chunk to the
 * track as it arrives from [com.aipet.wear.net.PetWebSocketClient] — playback
 * starts as soon as the buffer has enough data for the first chunk, not
 * after the whole reply has been received.
 *
 * OPE-232: [write] queues PCM into `AudioTrack`'s internal buffer and
 * returns immediately — the audio keeps physically playing out the speaker
 * for a while *after* the last `write()` call and after the server's
 * end-of-reply signal has already arrived (that signal only means "no more
 * bytes are coming," not "the speaker has finished playing what it already
 * has"). [totalFramesWritten]/[awaitDrained] exist so callers (MainActivity)
 * can key the SPEAKING→IDLE UI transition off audio actually finishing,
 * instead of off the network signal — fixes the bug where the tiger's
 * speaking animation (and screen-on) outlived the audio by a beat, or in
 * the other direction, cut audio off early.
 */
class AudioTrackPlayer(private val sampleRate: Int) {

    companion object {
        private const val TAG = "AudioTrackPlayer"

        // Drain-polling interval. Cheap and coarse on purpose — this is a
        // "wait for audio to finish" latch, not a UI animation, so 30ms of
        // slop is inaudible/invisible but keeps the polling loop light.
        private const val DRAIN_POLL_INTERVAL_MS = 30L

        // Safety net: never wait more than this for a drain, in case
        // `playbackHeadPosition` ever stalls (e.g. underlying AudioTrack in
        // a bad state) — better to flip to IDLE a bit early than to hang
        // the UI in SPEAKING forever waiting on a position that never
        // advances again.
        private const val DRAIN_TIMEOUT_MS = 15_000L
    }

    private var audioTrack: AudioTrack? = null

    // PCM16 mono: 2 bytes per sample/frame. Tracks how many frames have been
    // handed to AudioTrack so awaitDrained() knows what "fully played" means
    // for *this* reply.
    private var totalFramesWritten: Long = 0L

    fun start() {
        val minBufferSize = AudioTrack.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBufferSize <= 0) {
            Log.e(TAG, "AudioTrack.getMinBufferSize failed: $minBufferSize")
            return
        }

        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_ASSISTANT)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(minBufferSize * 2)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()

        audioTrack = track
        track.play()
        Log.d(TAG, "Playback started @ ${sampleRate}Hz")
    }

    /** Writes one chunk of PCM16 audio. Blocks briefly if the internal buffer is full (by design for streaming). */
    fun write(pcm16: ByteArray) {
        val track = audioTrack ?: return
        val written = track.write(pcm16, 0, pcm16.size)
        if (written < 0) {
            Log.e(TAG, "AudioTrack.write error: $written")
        } else {
            totalFramesWritten += written / 2 // PCM16 mono: 2 bytes/frame
        }
    }

    /**
     * OPE-232: suspends until every frame handed to [write] so far has
     * actually finished playing (`playbackHeadPosition` catches up to
     * [totalFramesWritten]), or until [DRAIN_TIMEOUT_MS] elapses, whichever
     * comes first. Does *not* stop/release the track — call [stop]
     * afterwards once the caller is done with it. Returns immediately if
     * nothing was ever written (e.g. a reply with no audio).
     */
    suspend fun awaitDrained() {
        val track = audioTrack ?: return
        if (totalFramesWritten <= 0) return

        val deadline = System.currentTimeMillis() + DRAIN_TIMEOUT_MS
        while (true) {
            val played = track.playbackHeadPosition.toLong() and 0xFFFFFFFFL
            if (played >= totalFramesWritten) return
            if (System.currentTimeMillis() >= deadline) {
                Log.w(TAG, "awaitDrained() timed out after ${DRAIN_TIMEOUT_MS}ms (played=$played, total=$totalFramesWritten)")
                return
            }
            delay(DRAIN_POLL_INTERVAL_MS)
        }
    }

    fun stop() {
        audioTrack?.let {
            try {
                it.stop()
            } catch (e: IllegalStateException) {
                Log.w(TAG, "AudioTrack.stop() failed", e)
            }
            it.release()
        }
        audioTrack = null
        Log.d(TAG, "Playback stopped")
    }
}
