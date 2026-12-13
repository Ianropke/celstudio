import Foundation
import Vision
import CoreImage
import AppKit

let sharedContext = CIContext(options: nil)

func writeGrayPng(_ ciImage: CIImage, to outURL: URL, targetWidth: Int, targetHeight: Int) -> Bool {
    let ext = ciImage.extent
    if ext.width < 1 || ext.height < 1 { return false }
    let sx = CGFloat(targetWidth) / ext.width
    let sy = CGFloat(targetHeight) / ext.height
    let scaled = ciImage
        .transformed(by: CGAffineTransform(translationX: -ext.origin.x, y: -ext.origin.y))
        .transformed(by: CGAffineTransform(scaleX: sx, y: sy))
    let rect = CGRect(x: 0, y: 0, width: targetWidth, height: targetHeight)
    guard let cg = sharedContext.createCGImage(scaled, from: rect) else { return false }
    let rep = NSBitmapImageRep(cgImage: cg)
    guard let png = rep.representation(using: .png, properties: [:]) else { return false }
    do {
        try png.write(to: outURL)
        return true
    } catch {
        return false
    }
}

func runForegroundMask(ciImage: CIImage, width: Int, height: Int, outURL: URL) -> Bool {
    if #available(macOS 14.0, *) {
        let req = VNGenerateForegroundInstanceMaskRequest()
        let handler = VNImageRequestHandler(ciImage: ciImage, options: [:])
        do {
            try handler.perform([req])
            if let obs = req.results?.first {
                let instances = obs.allInstances
                if !instances.isEmpty {
                    let pb = try obs.generateScaledMaskForImage(forInstances: instances, from: handler)
                    let maskCI = CIImage(cvPixelBuffer: pb)
                    return writeGrayPng(maskCI, to: outURL, targetWidth: width, targetHeight: height)
                }
            }
        } catch {
            // Fall through to person segmentation
        }
    }
    return false
}

func runPersonMask(ciImage: CIImage, width: Int, height: Int, outURL: URL) -> Bool {
    let req = VNGeneratePersonSegmentationRequest()
    req.qualityLevel = .accurate
    req.outputPixelFormat = kCVPixelFormatType_OneComponent8
    let handler = VNImageRequestHandler(ciImage: ciImage, options: [:])
    do {
        try handler.perform([req])
        if let obs = req.results?.first {
            let maskCI = CIImage(cvPixelBuffer: obs.pixelBuffer)
            return writeGrayPng(maskCI, to: outURL, targetWidth: width, targetHeight: height)
        }
    } catch {
        return false
    }
    return false
}

func processSingleFile(inURL: URL, outURL: URL, mode: String) -> Bool {
    guard let ciImage = CIImage(contentsOf: inURL, options: [.applyOrientationProperty: true]) else {
        return false
    }
    let width = Int(round(ciImage.extent.width))
    let height = Int(round(ciImage.extent.height))
    if width < 2 || height < 2 { return false }

    if mode == "person" {
        return runPersonMask(ciImage: ciImage, width: width, height: height, outURL: outURL)
    }
    if runForegroundMask(ciImage: ciImage, width: width, height: height, outURL: outURL) {
        return true
    }
    return runPersonMask(ciImage: ciImage, width: width, height: height, outURL: outURL)
}

let args = CommandLine.arguments
if args.count >= 4 && args[1] == "--batch" {
    let inDir = URL(fileURLWithPath: args[2], isDirectory: true)
    let outDir = URL(fileURLWithPath: args[3], isDirectory: true)
    let mode = args.count >= 5 ? args[4].lowercased() : "person"
    let fm = FileManager.default
    try? fm.createDirectory(at: outDir, withIntermediateDirectories: true)
    let files = ((try? fm.contentsOfDirectory(at: inDir, includingPropertiesForKeys: nil)) ?? [])
        .filter { ["png", "jpg", "jpeg", "webp"].contains($0.pathExtension.lowercased()) }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }
    var okCount = 0
    for fURL in files {
        let stem = fURL.deletingPathExtension().lastPathComponent
        let outURL = outDir.appendingPathComponent("\(stem).png")
        if processSingleFile(inURL: fURL, outURL: outURL, mode: mode) {
            okCount += 1
        }
    }
    print("BATCH_DONE:\(okCount)/\(files.count)")
    exit(okCount > 0 ? 0 : 2)
}

if args.count < 3 {
    fputs("Usage: vision_segment <input_image> <output_mask_png> [person|foreground]\n       vision_segment --batch <input_dir> <output_dir> [person|foreground]\n", stderr)
    exit(1)
}

let inURL = URL(fileURLWithPath: args[1])
let outURL = URL(fileURLWithPath: args[2])
let mode = args.count >= 4 ? args[3].lowercased() : "foreground"
exit(processSingleFile(inURL: inURL, outURL: outURL, mode: mode) ? 0 : 2)
