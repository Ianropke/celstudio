import AppKit
import CoreImage
import CoreML
import Foundation
import Vision

let sharedCI = CIContext(options: [.useSoftwareRenderer: false])

func loadCGImage(from url: URL) -> CGImage? {
    guard let data = try? Data(contentsOf: url),
          let rep = NSBitmapImageRep(data: data) else {
        return nil
    }
    return rep.cgImage
}

func saveGrayPNG(_ buffer: [UInt8], width: Int, height: Int, to outURL: URL) -> Bool {
    guard width > 0, height > 0, buffer.count == width * height else { return false }
    let cs = CGColorSpaceCreateDeviceGray()
    let data = Data(buffer)
    guard let provider = CGDataProvider(data: data as CFData),
          let cg = CGImage(
              width: width,
              height: height,
              bitsPerComponent: 8,
              bitsPerPixel: 8,
              bytesPerRow: width,
              space: cs,
              bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
              provider: provider,
              decode: nil,
              shouldInterpolate: true,
              intent: .defaultIntent
          ) else {
        return false
    }
    let rep = NSBitmapImageRep(cgImage: cg)
    guard let png = rep.representation(using: .png, properties: [:]) else { return false }
    try? FileManager.default.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)
    return (try? png.write(to: outURL)) != nil
}

func extractFloats(from request: VNRequest) -> (vals: [Float], w: Int, h: Int)? {
    if let pbObs = request.results?.first as? VNPixelBufferObservation {
        return floatsFromPixelBuffer(pbObs.pixelBuffer)
    }
    if let fvObs = request.results?.first as? VNCoreMLFeatureValueObservation {
        if let pb = fvObs.featureValue.imageBufferValue {
            return floatsFromPixelBuffer(pb)
        }
        if let ma = fvObs.featureValue.multiArrayValue {
            return floatsFromMultiArray(ma)
        }
    }
    return nil
}

func floatsFromPixelBuffer(_ pb: CVPixelBuffer) -> (vals: [Float], w: Int, h: Int)? {
    CVPixelBufferLockBaseAddress(pb, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
    let w = CVPixelBufferGetWidth(pb)
    let h = CVPixelBufferGetHeight(pb)
    let bpr = CVPixelBufferGetBytesPerRow(pb)
    let fmt = CVPixelBufferGetPixelFormatType(pb)
    guard let base = CVPixelBufferGetBaseAddress(pb), w > 0, h > 0 else { return nil }

    var out = [Float](repeating: 0, count: w * h)
    if fmt == kCVPixelFormatType_OneComponent32Float {
        for y in 0..<h {
            let row = base.advanced(by: y * bpr).assumingMemoryBound(to: Float.self)
            for x in 0..<w { out[y * w + x] = row[x] }
        }
    } else if fmt == kCVPixelFormatType_OneComponent16Half {
        for y in 0..<h {
            let row = base.advanced(by: y * bpr).assumingMemoryBound(to: Float16.self)
            for x in 0..<w { out[y * w + x] = Float(row[x]) }
        }
    } else if fmt == kCVPixelFormatType_OneComponent8 {
        for y in 0..<h {
            let row = base.advanced(by: y * bpr).assumingMemoryBound(to: UInt8.self)
            for x in 0..<w { out[y * w + x] = Float(row[x]) / 255.0 }
        }
    } else {
        let ci = CIImage(cvPixelBuffer: pb)
        var rgba = [UInt8](repeating: 0, count: w * h * 4)
        let rect = CGRect(x: 0, y: 0, width: w, height: h)
        sharedCI.render(ci, toBitmap: &rgba, rowBytes: w * 4, bounds: rect, format: .RGBA8, colorSpace: CGColorSpaceCreateDeviceRGB())
        for i in 0..<(w * h) { out[i] = Float(rgba[i * 4]) / 255.0 }
    }
    return (out, w, h)
}

func floatsFromMultiArray(_ ma: MLMultiArray) -> (vals: [Float], w: Int, h: Int)? {
    let shape = ma.shape.map { $0.intValue }
    guard shape.count >= 2 else { return nil }
    let h = shape[shape.count - 2]
    let w = shape[shape.count - 1]
    guard w > 0, h > 0 else { return nil }
    let count = w * h
    var out = [Float](repeating: 0, count: count)
    switch ma.dataType {
    case .float32:
        let ptr = ma.dataPointer.assumingMemoryBound(to: Float.self)
        for i in 0..<count { out[i] = ptr[i] }
    case .float16:
        let ptr = ma.dataPointer.assumingMemoryBound(to: Float16.self)
        for i in 0..<count { out[i] = Float(ptr[i]) }
    case .double:
        let ptr = ma.dataPointer.assumingMemoryBound(to: Double.self)
        for i in 0..<count { out[i] = Float(ptr[i]) }
    default:
        for y in 0..<h {
            for x in 0..<w {
                let idx = shape.count == 3 ? [0, y, x] as [NSNumber] : [y, x] as [NSNumber]
                out[y * w + x] = ma[idx].floatValue
            }
        }
    }
    return (out, w, h)
}

func resizeGrayBytes(_ src: [UInt8], sw: Int, sh: Int, dw: Int, dh: Int) -> [UInt8] {
    if sw == dw && sh == dh { return src }
    let cs = CGColorSpaceCreateDeviceGray()
    let data = Data(src)
    guard let provider = CGDataProvider(data: data as CFData),
          let cg = CGImage(
              width: sw, height: sh, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: sw,
              space: cs, bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
              provider: provider, decode: nil, shouldInterpolate: true, intent: .defaultIntent
          ) else { return [UInt8](repeating: 128, count: dw * dh) }
    var dst = [UInt8](repeating: 0, count: dw * dh)
    dst.withUnsafeMutableBytes { ptr in
        if let ctx = CGContext(
            data: ptr.baseAddress, width: dw, height: dh,
            bitsPerComponent: 8, bytesPerRow: dw, space: cs,
            bitmapInfo: CGImageAlphaInfo.none.rawValue
        ) {
            ctx.interpolationQuality = .high
            ctx.draw(cg, in: CGRect(x: 0, y: 0, width: dw, height: dh))
        }
    }
    return dst
}

func loadCompiledDepthModel(explicitPath: String?) throws -> VNCoreMLModel {
    let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    let exeDir = URL(fileURLWithPath: CommandLine.arguments[0]).deletingLastPathComponent().deletingLastPathComponent()
    var candidates: [URL] = []
    if let p = explicitPath, !p.isEmpty {
        candidates.append(URL(fileURLWithPath: p))
    }
    for base in [cwd, exeDir] {
        candidates.append(base.appendingPathComponent("models/DepthAnythingV2SmallF16.mlmodelc"))
        candidates.append(base.appendingPathComponent("models/DepthAnythingV2SmallF16.mlpackage"))
    }
    var resolvedModelURL: URL? = nil
    for c in candidates where FileManager.default.fileExists(atPath: c.path) {
        if c.pathExtension == "mlpackage" {
            let compiledDest = c.deletingPathExtension().appendingPathExtension("mlmodelc")
            if !FileManager.default.fileExists(atPath: compiledDest.path) {
                let tmpCompiled = try MLModel.compileModel(at: c)
                try? FileManager.default.removeItem(at: compiledDest)
                try FileManager.default.copyItem(at: tmpCompiled, to: compiledDest)
                try? FileManager.default.removeItem(at: tmpCompiled)
            }
            resolvedModelURL = compiledDest
        } else {
            resolvedModelURL = c
        }
        break
    }
    guard let modelURL = resolvedModelURL else {
        throw NSError(domain: "CelDepth", code: 404, userInfo: [NSLocalizedDescriptionKey: "DepthAnythingV2SmallF16 model not found"])
    }
    let cfg = MLModelConfiguration()
    cfg.computeUnits = .all
    let mlModel = try MLModel(contentsOf: modelURL, configuration: cfg)
    return try VNCoreMLModel(for: mlModel)
}

func inferDepth(vnModel: VNCoreMLModel, inURL: URL, outURL: URL) -> Bool {
    guard let cg = loadCGImage(from: inURL) else { return false }
    let origW = cg.width
    let origH = cg.height
    let req = VNCoreMLRequest(model: vnModel)
    req.imageCropAndScaleOption = .scaleFill
    let handler = VNImageRequestHandler(cgImage: cg, options: [:])
    do {
        try handler.perform([req])
    } catch {
        fputs("VISION_ERR: \(error)\n", stderr)
        return false
    }
    guard let (vals, rw, rh) = extractFloats(from: req), !vals.isEmpty else {
        fputs("EXTRACT_ERR: no results\n", stderr)
        return false
    }
    var vmin = Float.greatestFiniteMagnitude
    var vmax = -Float.greatestFiniteMagnitude
    for v in vals where v.isFinite {
        if v < vmin { vmin = v }
        if v > vmax { vmax = v }
    }
    let span = max(1e-6, vmax - vmin)
    var graySmall = [UInt8](repeating: 0, count: rw * rh)
    for i in 0..<min(graySmall.count, vals.count) {
        let norm = max(0.0, min(1.0, (vals[i] - vmin) / span))
        graySmall[i] = UInt8(round(norm * 255.0))
    }
    let grayFull = resizeGrayBytes(graySmall, sw: rw, sh: rh, dw: origW, dh: origH)
    return saveGrayPNG(grayFull, width: origW, height: origH, to: outURL)
}

let args = CommandLine.arguments
if args.count >= 4 && args[1] == "--batch" {
    let inDir = URL(fileURLWithPath: args[2])
    let outDir = URL(fileURLWithPath: args[3])
    let modelArg = args.count > 4 ? args[4] : nil
    do {
        let vnModel = try loadCompiledDepthModel(explicitPath: modelArg)
        try FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        let files = (try? FileManager.default.contentsOfDirectory(at: inDir, includingPropertiesForKeys: nil)) ?? []
        let imgs = files.filter { ["jpg", "jpeg", "png", "webp"].contains($0.pathExtension.lowercased()) }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
        var okCount = 0
        for imgURL in imgs {
            let outURL = outDir.appendingPathComponent(imgURL.deletingPathExtension().lastPathComponent + ".png")
            if inferDepth(vnModel: vnModel, inURL: imgURL, outURL: outURL) {
                okCount += 1
            }
        }
        print("DEPTH_BATCH_DONE:\(okCount)/\(imgs.count)")
    } catch {
        fputs("DEPTH_ERR: \(error)\n", stderr)
        exit(2)
    }
} else if args.count >= 3 {
    let inURL = URL(fileURLWithPath: args[1])
    let outURL = URL(fileURLWithPath: args[2])
    let modelArg = args.count > 3 ? args[3] : nil
    do {
        let vnModel = try loadCompiledDepthModel(explicitPath: modelArg)
        if inferDepth(vnModel: vnModel, inURL: inURL, outURL: outURL) {
            print("DEPTH_OK:\(outURL.path)")
        } else {
            fputs("DEPTH_FAIL\n", stderr)
            exit(1)
        }
    } catch {
        fputs("DEPTH_ERR: \(error)\n", stderr)
        exit(2)
    }
} else {
    fputs("Usage: depth_anything <input_img> <output_depth_png> [model_path] | --batch <in_dir> <out_dir> [model_path]\n", stderr)
    exit(2)
}
