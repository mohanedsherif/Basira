import ExpoModulesCore
import Foundation
import Vision

// On-device OCR with Apple Vision (VNRecognizeTextRequest, accurate level). The languages are
// discovered at runtime from supportedRecognitionLanguages(): Arabic is reported only if this
// iOS version actually supports it, never assumed. The image stays in memory.
public class BasiraOcrModule: Module {
  private func supportedLanguages() -> [String] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    return (try? request.supportedRecognitionLanguages()) ?? []
  }

  private func shortCodes(_ identifiers: [String]) -> [String] {
    var out: [String] = []
    for id in identifiers {
      let code = String(id.split(separator: "-").first ?? Substring(id)).lowercased()
      if !out.contains(code) { out.append(code) }
    }
    return out
  }

  public func definition() -> ModuleDefinition {
    Name("BasiraOcr")

    Function("capabilities") { () -> [String: Any] in
      return [
        "engine": "apple_vision",
        "languages": self.shortCodes(self.supportedLanguages()),
        "offline": true,
        "handwriting": true
      ]
    }

    AsyncFunction("recognizeAsync") { (base64Jpeg: String, languages: [String], promise: Promise) in
      let started = Date()
      guard let data = Data(base64Encoded: base64Jpeg, options: .ignoreUnknownCharacters) else {
        promise.reject("image_decode_failed", "The image data is not valid base64")
        return
      }
      let supported = self.supportedLanguages()
      // Keep the caller's order (preferred language first), limited to what this OS supports.
      var wanted: [String] = []
      for short in languages {
        for id in supported where id.lowercased().hasPrefix(short.lowercased()) && !wanted.contains(id) {
          wanted.append(id)
        }
      }
      if !languages.isEmpty && wanted.isEmpty {
        promise.reject("unsupported_language", "This iPhone cannot read the requested language")
        return
      }
      let request = VNRecognizeTextRequest { request, error in
        if let error = error {
          promise.reject("provider_error", error.localizedDescription)
          return
        }
        let observations = (request.results as? [VNRecognizedTextObservation]) ?? []
        // Vision's boxes have their origin at the bottom left: sort top to bottom, then left to right.
        let sorted = observations.sorted {
          let a = $0.boundingBox, b = $1.boundingBox
          if abs(a.midY - b.midY) > min(a.height, b.height) / 2 { return a.midY > b.midY }
          return a.minX < b.minX
        }
        var lines: [[String: Any]] = []
        for observation in sorted {
          guard let best = observation.topCandidates(1).first else { continue }
          lines.append(["text": best.string, "language": NSNull(), "confidence": Double(best.confidence)])
        }
        promise.resolve([
          "engine": "apple_vision",
          "lines": lines,
          "ms": Int(Date().timeIntervalSince(started) * 1000)
        ])
      }
      request.recognitionLevel = .accurate
      request.usesLanguageCorrection = true
      if !wanted.isEmpty { request.recognitionLanguages = wanted }
      let handler = VNImageRequestHandler(data: data, options: [:])
      DispatchQueue.global(qos: .userInitiated).async {
        do {
          try handler.perform([request])
        } catch {
          promise.reject("provider_error", error.localizedDescription)
        }
      }
    }
  }
}
