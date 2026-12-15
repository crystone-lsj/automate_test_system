import Foundation
import Vision

struct Line: Encodable {
    let label: String
    let confidence: Float
    let x, y, width, height: CGFloat
}
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.recognitionLanguages = ["zh-Hans", "en-US"]
request.usesLanguageCorrection = false
let image = URL(fileURLWithPath: CommandLine.arguments[1])
do {
    try VNImageRequestHandler(url: image).perform([request])
} catch {
    FileHandle.standardError.write(Data("Vision recognition unavailable\n".utf8))
    exit(1)
}
let lines = (request.results ?? []).compactMap { observation -> Line? in
    guard let best = observation.topCandidates(1).first else { return nil }
    let box = observation.boundingBox
    return Line(label: best.string, confidence: best.confidence, x: box.minX, y: 1 - box.maxY, width: box.width, height: box.height)
}
FileHandle.standardOutput.write(try JSONEncoder().encode(lines))
