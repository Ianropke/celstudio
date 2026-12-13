import Foundation
import Vision
import CoreImage
import AppKit

func writeGrayPng(_ ciImage: CIImage, to outURL: URL, targetWidth: Int, targetHeight: Int) -> Bool {
    let ctx = CIContext(options: nil)
    let ext = ciImage.extent
    if ext.width < 1 || ext.height < 1 { return false }
    let sx = CGFloat(targetWidth) / ext.width
    let sy = CGFloat(targetHeight) / ext.height
    let scaled = ciImage
        .transformed(by: CGAffineTransform(translationX: -ext.origin.x, y: -ext.origin.y))
        .transformed(by: CGAffineTransform(scaleX: sx, y: sy))
    let rect = CGRect(x: 0, y: 0, width: targetWidth, height: targetHeight)
    guard let cg = ctx.createCGImage(scaled, from: rect) else { return false }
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

let args = CommandLine.arguments
if args.count < 3 {
    fputs("Usage: vision_segment <input_image> <output_mask_png> [person|foreground]\n", stderr)
    exit(1)
}

let inURL = URL(fileURLWithPath: args[1])
let outURL = URL(fileURLWithPath: args[2])
let mode = args.count >= 4 ? args[3].lowercased() : "foreground"

guard let ciImage = CIImage(contentsOf: inURL, options: [.applyOrientationProperty: true]) else {
    fputs("Failed to load input image\n", stderr)
    exit(1)
}

let width = Int(round(ciImage.extent.width))
let height = Int(round(ciImage.extent.height))
if width < 2 || height < 2 {
    fputs("Invalid image dimensions\n", stderr)
    exit(1)
}

var ok = false
if mode == "person" {
    ok = runPersonMask(ciImage: ciImage, width: width, height: height, outURL: outURL)
} else {
    ok = runForegroundMask(ciImage: ciImage, width: width, height: height, outURL: outURL)
    if !ok {
        ok = runPersonMask(ciImage: ciImage, width: width, height: height, outURL: outURL)
    }
}

exit(ok ? 0 : 2)
