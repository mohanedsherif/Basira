package expo.modules.basiraocr

import android.graphics.BitmapFactory
import android.os.SystemClock
import android.util.Base64
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import expo.modules.kotlin.Promise
import expo.modules.kotlin.exception.CodedException
import expo.modules.kotlin.modules.Module
import expo.modules.kotlin.modules.ModuleDefinition

// On-device OCR with ML Kit Text Recognition v2, Latin script (English and other Latin-script
// languages). Arabic is NOT supported by any ML Kit text model; capabilities() says so, and the
// JavaScript worker never sends an Arabic-only request here.
//
// The image arrives as base64 JPEG inside the app process (JS -> native), is decoded in memory
// and never written to disk. Confidence is not returned: the value is not used to decide anything
// on this path, and null is honest where a number might be misread as calibrated.
class BasiraOcrModule : Module() {
  private val recognizer by lazy { TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS) }

  override fun definition() = ModuleDefinition {
    Name("BasiraOcr")

    Function("capabilities") {
      mapOf(
        "engine" to "mlkit_latin",
        "languages" to listOf("en"),
        "offline" to true,
        "handwriting" to false
      )
    }

    AsyncFunction("recognizeAsync") { base64Jpeg: String, languages: List<String>, promise: Promise ->
      val started = SystemClock.elapsedRealtime()
      val bytes = try {
        Base64.decode(base64Jpeg, Base64.DEFAULT)
      } catch (e: IllegalArgumentException) {
        promise.reject(CodedException("image_decode_failed", "The image data is not valid base64", e))
        return@AsyncFunction
      }
      val bitmap = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
      if (bitmap == null) {
        promise.reject(CodedException("image_decode_failed", "The image could not be decoded", null))
        return@AsyncFunction
      }
      recognizer.process(InputImage.fromBitmap(bitmap, 0))
        .addOnSuccessListener { text ->
          val lines = ArrayList<Map<String, Any?>>()
          for (block in text.textBlocks) {
            for (line in block.lines) {
              lines.add(mapOf(
                "text" to line.text,
                "language" to line.recognizedLanguage,
                "confidence" to null
              ))
            }
          }
          bitmap.recycle()
          promise.resolve(mapOf(
            "engine" to "mlkit_latin",
            "lines" to lines,
            "ms" to (SystemClock.elapsedRealtime() - started)
          ))
        }
        .addOnFailureListener { e ->
          bitmap.recycle()
          promise.reject(CodedException("provider_error", e.message ?: "ML Kit failed", e))
        }
    }
  }
}
