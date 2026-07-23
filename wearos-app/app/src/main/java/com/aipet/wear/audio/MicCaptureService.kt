package com.aipet.wear.audio

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Binder
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/**
 * OPE-195: push-to-talk mic capture.
 *
 * A foreground service (required on Wear OS to keep recording once the
 * screen dims or the app isn't in the foreground — plain AudioRecord in an
 * Activity gets throttled/killed by background restrictions) that captures
 * 16kHz mono PCM16 while [startCapture] is active, and stops on [stopCapture].
 *
 * Emits captured chunks via [AudioChunkListener] — for now (before OPE-196's
 * WebSocket client exists) [MainActivity] just accumulates them and writes a
 * .wav file so capture can be verified independently, matching how OPE-190
 * proved the Mac-side pipeline before wiring in networking.
 */
class MicCaptureService : Service() {

    companion object {
        const val SAMPLE_RATE = 16000
        private const val CHANNEL_ID = "mic_capture"
        private const val NOTIFICATION_ID = 1
        private const val TAG = "MicCaptureService"
    }

    fun interface AudioChunkListener {
        fun onChunk(pcm16: ByteArray)
    }

    inner class LocalBinder : Binder() {
        fun getService(): MicCaptureService = this@MicCaptureService
    }

    private val binder = LocalBinder()
    private var audioRecord: AudioRecord? = null
    private var captureJob: Job? = null
    private val serviceScope = CoroutineScope(Dispatchers.Default)
    private var listener: AudioChunkListener? = null

    var isRecording: Boolean = false
        private set

    override fun onBind(intent: Intent?): IBinder = binder

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    fun setListener(l: AudioChunkListener?) {
        listener = l
    }

    /** Starts the foreground notification + AudioRecord capture loop. No-op if already recording. */
    fun startCapture() {
        if (isRecording) return

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            Log.e(TAG, "RECORD_AUDIO permission not granted — cannot start capture")
            return
        }

        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }

        val minBufferSize = AudioRecord.getMinBufferSize(
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBufferSize <= 0) {
            Log.e(TAG, "AudioRecord.getMinBufferSize failed: $minBufferSize")
            return
        }
        val bufferSize = minBufferSize * 2

        val record = AudioRecord(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufferSize,
        )

        if (record.state != AudioRecord.STATE_INITIALIZED) {
            Log.e(TAG, "AudioRecord failed to initialize")
            record.release()
            return
        }

        audioRecord = record
        record.startRecording()
        isRecording = true

        // 20ms frames (320 samples @ 16kHz) to match the server's VAD frame
        // size (see server.py FRAME_MS) — keeps the two sides symmetric once
        // OPE-196 streams these frames over the WebSocket.
        val frameSamples = SAMPLE_RATE / 50
        val frameBytes = frameSamples * 2

        captureJob = serviceScope.launch {
            val buffer = ByteArray(frameBytes)
            while (isRecording) {
                val read = record.read(buffer, 0, buffer.size)
                if (read > 0) {
                    val chunk = if (read == buffer.size) buffer.copyOf() else buffer.copyOf(read)
                    listener?.onChunk(chunk)
                } else if (read < 0) {
                    Log.e(TAG, "AudioRecord.read error: $read")
                    break
                }
            }
        }

        Log.d(TAG, "Capture started")
    }

    /** Stops capture and the foreground notification. Safe to call if not recording. */
    fun stopCapture() {
        if (!isRecording) return
        isRecording = false
        captureJob?.cancel()
        captureJob = null

        audioRecord?.let {
            try {
                it.stop()
            } catch (e: IllegalStateException) {
                Log.w(TAG, "AudioRecord.stop() failed", e)
            }
            it.release()
        }
        audioRecord = null

        stopForeground(STOP_FOREGROUND_REMOVE)
        Log.d(TAG, "Capture stopped")
    }

    override fun onDestroy() {
        stopCapture()
        super.onDestroy()
    }

    private fun createNotificationChannel() {
        val channel = NotificationChannel(
            CHANNEL_ID,
            "Pip is listening",
            NotificationManager.IMPORTANCE_LOW,
        )
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(channel)
    }

    private fun buildNotification(): Notification {
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("Pip is listening…")
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }
}
