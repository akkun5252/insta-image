// macOS Vision で画像内の日本語テキストを認識し、1行ずつ "y<TAB>x<TAB>text" で出力する
// 使い方: swift ocr.swift <image>...   （複数画像は "### <path>" 区切り）
import Foundation
import Vision
import AppKit

for path in CommandLine.arguments.dropFirst() {
    print("### \(path)")
    guard let img = NSImage(contentsOfFile: path),
          let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        print("ERROR\tcannot load"); continue
    }
    let req = VNRecognizeTextRequest()
    req.recognitionLevel = .accurate
    req.recognitionLanguages = ["ja-JP"]
    req.usesLanguageCorrection = false
    try? VNImageRequestHandler(cgImage: cg, options: [:]).perform([req])
    for obs in req.results ?? [] {
        guard let t = obs.topCandidates(1).first?.string else { continue }
        let b = obs.boundingBox  // 0-1, 原点は左下
        print(String(format: "%.3f\t%.3f\t", 1 - b.maxY, b.minX) + t)
    }
}
