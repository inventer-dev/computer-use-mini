import Foundation
import Vision

struct OCRInput: Decodable {
    let text: String
    let case_sensitive: Bool
}

struct OCRBox: Encodable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

struct OCRMatch: Encodable {
    let text: String
    let box: OCRBox
}

func normalized(_ value: String) -> String {
    value.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
}

do {
    guard CommandLine.arguments.count == 2 else {
        throw NSError(domain: "computer-use-mini", code: 1)
    }
    let inputData = FileHandle.standardInput.readDataToEndOfFile()
    let input = try JSONDecoder().decode(OCRInput.self, from: inputData)
    let target = normalized(input.text)
    guard !target.isEmpty else {
        throw NSError(domain: "computer-use-mini", code: 2)
    }

    let request = VNRecognizeTextRequest()
    // Fast recognition is sufficient for an exact-label gate and avoids a
    // slow one-time load of the accurate recognition assets.
    request.recognitionLevel = .fast
    request.usesLanguageCorrection = false
    let handler = VNImageRequestHandler(
        url: URL(fileURLWithPath: CommandLine.arguments[1]),
        options: [:]
    )
    try handler.perform([request])

    let matches = (request.results ?? []).compactMap { observation -> OCRMatch? in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let label = normalized(candidate.string)
        let equal = input.case_sensitive
            ? label == target
            : label.compare(target, options: [.caseInsensitive]) == .orderedSame
        guard equal else { return nil }
        let rect = observation.boundingBox
        return OCRMatch(
            text: label,
            box: OCRBox(
                x: Double(rect.origin.x),
                y: Double(rect.origin.y),
                width: Double(rect.size.width),
                height: Double(rect.size.height)
            )
        )
    }

    let output = try JSONEncoder().encode(matches)
    FileHandle.standardOutput.write(output)
    FileHandle.standardOutput.write(Data([0x0A]))
} catch {
    fputs("Apple Vision OCR failed\n", stderr)
    exit(1)
}
