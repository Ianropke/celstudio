import CoreGraphics
import CoreImage
import Foundation
import Metal

func readExact(fd: Int32, count: Int) -> Data? {
    if count == 0 { return Data() }
    var buf = [UInt8](repeating: 0, count: count)
    var readTotal = 0
    while readTotal < count {
        let n = buf.withUnsafeMutableBytes { ptr -> Int in
            Darwin.read(fd, ptr.baseAddress!.advanced(by: readTotal), count - readTotal)
        }
        if n <= 0 {
            if n < 0 && errno == EINTR { continue }
            return nil
        }
        readTotal += n
    }
    return Data(buf)
}

func writeExact(fd: Int32, data: Data) -> Bool {
    var written = 0
    let count = data.count
    while written < count {
        let n = data.withUnsafeBytes { ptr -> Int in
            Darwin.write(fd, ptr.baseAddress!.advanced(by: written), count - written)
        }
        if n <= 0 {
            if n < 0 && errno == EINTR { continue }
            return false
        }
        written += n
    }
    return true
}

func makeCIImageRGBA(_ data: Data, w: Int, h: Int, cs: CGColorSpace) -> CIImage {
    return CIImage(
        bitmapData: data,
        bytesPerRow: w * 4,
        size: CGSize(width: w, height: h),
        format: .RGBA8,
        colorSpace: cs
    )
}

func rgbToRGBA(_ rgb: Data, w: Int, h: Int) -> Data {
    let n = w * h
    var rgba = Data(count: n * 4)
    rgb.withUnsafeBytes { srcPtr in
        rgba.withUnsafeMutableBytes { dstPtr in
            let s = srcPtr.bindMemory(to: UInt8.self)
            let d = dstPtr.bindMemory(to: UInt8.self)
            for i in 0..<n {
                let si = i * 3
                let di = i * 4
                d[di] = s[si]
                d[di + 1] = s[si + 1]
                d[di + 2] = s[si + 2]
                d[di + 3] = 255
            }
        }
    }
    return rgba
}

func buildDofMaskData(depth: Data, w: Int, h: Int, focusDepth: Float, focusBand: Float) -> Data {
    let n = w * h
    var mask = Data(count: n * 4)
    let denom = max(0.08, 1.0 - focusBand)
    depth.withUnsafeBytes { srcPtr in
        mask.withUnsafeMutableBytes { dstPtr in
            let s = srcPtr.bindMemory(to: UInt8.self)
            let d = dstPtr.bindMemory(to: UInt8.self)
            for i in 0..<n {
                let dv = Float(s[i]) / 255.0
                let dist = max(0.0, (abs(dv - focusDepth) - focusBand) / denom)
                let a = UInt8(max(0, min(255, Int((min(1.0, dist) * 255.0).rounded()))))
                let di = i * 4
                d[di] = a
                d[di + 1] = a
                d[di + 2] = a
                d[di + 3] = 255
            }
        }
    }
    return mask
}

func applyPostFX(
    ciContext: CIContext,
    cs: CGColorSpace,
    mainRGBA: Data,
    depthGray: Data?,
    paperRGB: Data?,
    w: Int,
    h: Int,
    params: [String: Any]
) -> Data {
    let extent = CGRect(x: 0, y: 0, width: w, height: h)
    var img = makeCIImageRGBA(mainRGBA, w: w, h: h, cs: cs)

    // 1. Depth-Aware Bokeh (CoreML Depth V2 -> CIMaskedVariableBlur on Metal GPU)
    let dofRadius = (params["dofRadius"] as? NSNumber)?.floatValue ?? 0.0
    if dofRadius > 0.25, let dData = depthGray {
        let focusDepth = (params["focusDepth"] as? NSNumber)?.floatValue ?? 0.65
        let focusBand = (params["focusBand"] as? NSNumber)?.floatValue ?? 0.16
        let maskRGBA = buildDofMaskData(depth: dData, w: w, h: h, focusDepth: focusDepth, focusBand: focusBand)
        let maskCI = makeCIImageRGBA(maskRGBA, w: w, h: h, cs: cs)
        if let blur = CIFilter(name: "CIMaskedVariableBlur") {
            blur.setValue(img.clampedToExtent(), forKey: kCIInputImageKey)
            blur.setValue(maskCI, forKey: "inputMask")
            blur.setValue(min(30.0, dofRadius), forKey: kCIInputRadiusKey)
            if let out = blur.outputImage?.cropped(to: extent) {
                img = out
            }
        }
    }

    // 2. Photo-to-Sketch Comic GPU Blend (when photoStyle > 0.02)
    let photoStyle = (params["photoStyle"] as? NSNumber)?.floatValue ?? 0.0
    if photoStyle > 0.02 {
        var stylized = img
        if let comic = CIFilter(name: "CIComicEffect") {
            comic.setValue(img.clampedToExtent(), forKey: kCIInputImageKey)
            if let cOut = comic.outputImage?.cropped(to: extent) {
                stylized = cOut
            }
        }
        let mixAlpha = CGFloat(max(0.0, min(1.0, photoStyle)))
        if let alphaF = CIFilter(name: "CIColorMatrix") {
            alphaF.setValue(stylized, forKey: kCIInputImageKey)
            alphaF.setValue(CIVector(x: 0, y: 0, z: 0, w: mixAlpha), forKey: "inputAVector")
            if let fg = alphaF.outputImage, let comp = CIFilter(name: "CISourceOverCompositing") {
                comp.setValue(fg, forKey: kCIInputImageKey)
                comp.setValue(img, forKey: kCIInputBackgroundImageKey)
                if let out = comp.outputImage?.cropped(to: extent) {
                    img = out
                }
            }
        }
    }

    // 3. Physical Paper Texture Blend on GPU
    let paperStrength = (params["paperStrength"] as? NSNumber)?.floatValue ?? 0.0
    if paperStrength > 0.01, let pRGB = paperRGB {
        let pRGBA = rgbToRGBA(pRGB, w: w, h: h)
        let paperCI = makeCIImageRGBA(pRGBA, w: w, h: h, cs: cs)
        let modeName = (params["paperMode"] as? String ?? "multiply").lowercased()
        let filterName = modeName == "soft_light" ? "CISoftLightBlendMode"
            : (modeName == "overlay" ? "CIOverlayBlendMode" : "CIMultiplyBlendMode")
        if let bf = CIFilter(name: filterName) {
            bf.setValue(paperCI, forKey: kCIInputImageKey)
            bf.setValue(img, forKey: kCIInputBackgroundImageKey)
            if let blended = bf.outputImage?.cropped(to: extent),
               let alphaF = CIFilter(name: "CIColorMatrix") {
                let st = CGFloat(max(0.0, min(0.85, paperStrength)))
                alphaF.setValue(blended, forKey: kCIInputImageKey)
                alphaF.setValue(CIVector(x: 0, y: 0, z: 0, w: st), forKey: "inputAVector")
                if let fg = alphaF.outputImage, let comp = CIFilter(name: "CISourceOverCompositing") {
                    comp.setValue(fg, forKey: kCIInputImageKey)
                    comp.setValue(img, forKey: kCIInputBackgroundImageKey)
                    if let out = comp.outputImage?.cropped(to: extent) {
                        img = out
                    }
                }
            }
        }
    }

    // 4. Spider-Verse 3-frame CMYK / RGB Channel Shift on GPU
    // Keep alpha=1.0 on all three channel matrices so CoreImage premultiplication never zeroes G/B,
    // combine orthogonally via CIMaximumCompositing (max((R,0,0,1),(0,G,0,1),(0,0,B,1)) == (R,G,B,1)),
    // and clamp cleanly to [0,1] so downstream CIColorInvert never sees alpha > 1.
    let cmykOffset = (params["cmykOffset"] as? NSNumber)?.doubleValue ?? 0.0
    if cmykOffset >= 1.0 {
        let dx = min(14.0, cmykOffset)
        let rImg = img.clampedToExtent().transformed(by: CGAffineTransform(translationX: dx, y: 0)).cropped(to: extent)
        let bImg = img.clampedToExtent().transformed(by: CGAffineTransform(translationX: -dx, y: 0)).cropped(to: extent)
        if let rMat = CIFilter(name: "CIColorMatrix"),
           let gMat = CIFilter(name: "CIColorMatrix"),
           let bMat = CIFilter(name: "CIColorMatrix"),
           let max1 = CIFilter(name: "CIMaximumCompositing"),
           let max2 = CIFilter(name: "CIMaximumCompositing") {
            rMat.setValue(rImg, forKey: kCIInputImageKey)
            rMat.setValue(CIVector(x: 1, y: 0, z: 0, w: 0), forKey: "inputRVector")
            rMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputGVector")
            rMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputBVector")
            rMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 1), forKey: "inputAVector")

            gMat.setValue(img, forKey: kCIInputImageKey)
            gMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputRVector")
            gMat.setValue(CIVector(x: 0, y: 1, z: 0, w: 0), forKey: "inputGVector")
            gMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputBVector")
            gMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 1), forKey: "inputAVector")

            bMat.setValue(bImg, forKey: kCIInputImageKey)
            bMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputRVector")
            bMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputGVector")
            bMat.setValue(CIVector(x: 0, y: 0, z: 1, w: 0), forKey: "inputBVector")
            bMat.setValue(CIVector(x: 0, y: 0, z: 0, w: 1), forKey: "inputAVector")

            if let rr = rMat.outputImage, let gg = gMat.outputImage, let bb = bMat.outputImage {
                max1.setValue(rr, forKey: kCIInputImageKey)
                max1.setValue(gg, forKey: kCIInputBackgroundImageKey)
                if let rg = max1.outputImage {
                    max2.setValue(bb, forKey: kCIInputImageKey)
                    max2.setValue(rg, forKey: kCIInputBackgroundImageKey)
                    if var out = max2.outputImage?.cropped(to: extent) {
                        if let clamp = CIFilter(name: "CIColorClamp") {
                            clamp.setValue(out, forKey: kCIInputImageKey)
                            clamp.setValue(CIVector(x: 0, y: 0, z: 0, w: 0), forKey: "inputMinComponents")
                            clamp.setValue(CIVector(x: 1, y: 1, z: 1, w: 1), forKey: "inputMaxComponents")
                            if let clamped = clamp.outputImage?.cropped(to: extent) {
                                out = clamped
                            }
                        }
                        img = out
                    }
                }
            }
        }
    }

    // 5. Global Film Grade + Vignette on GPU
    let warmth = (params["warmth"] as? NSNumber)?.doubleValue ?? 0.0
    let contrast = (params["contrast"] as? NSNumber)?.doubleValue ?? 1.0
    let saturation = (params["saturation"] as? NSNumber)?.doubleValue ?? 1.0
    let vignette = (params["vignette"] as? NSNumber)?.doubleValue ?? 0.0

    if abs(warmth) > 0.01 {
        if let tt = CIFilter(name: "CITemperatureAndTint") {
            tt.setValue(img, forKey: kCIInputImageKey)
            tt.setValue(CIVector(x: 6500.0 - CGFloat(warmth) * 850.0, y: 0), forKey: "inputTargetNeutral")
            tt.setValue(CIVector(x: 6500.0, y: 0), forKey: "inputNeutral")
            if let out = tt.outputImage?.cropped(to: extent) { img = out }
        }
    }
    if abs(contrast - 1.0) > 0.01 || abs(saturation - 1.0) > 0.01 {
        if let cc = CIFilter(name: "CIColorControls") {
            cc.setValue(img, forKey: kCIInputImageKey)
            cc.setValue(contrast, forKey: kCIInputContrastKey)
            cc.setValue(saturation, forKey: kCIInputSaturationKey)
            if let out = cc.outputImage?.cropped(to: extent) { img = out }
        }
    }
    if vignette > 0.01 {
        if let vf = CIFilter(name: "CIVignette") {
            vf.setValue(img, forKey: kCIInputImageKey)
            vf.setValue(vignette * 1.4, forKey: kCIInputIntensityKey)
            vf.setValue(1.35, forKey: kCIInputRadiusKey)
            if let out = vf.outputImage?.cropped(to: extent) { img = out }
        }
    }

    // 6. Optional Metal Halftone Dot Screen (for Zine / Post-Punk / Pop)
    let halftoneWidth = (params["halftoneWidth"] as? NSNumber)?.doubleValue ?? 0.0
    if halftoneWidth >= 2.0 {
        if let hf = CIFilter(name: "CIDotScreen") {
            hf.setValue(img, forKey: kCIInputImageKey)
            hf.setValue(CIVector(x: CGFloat(w) * 0.5, y: CGFloat(h) * 0.5), forKey: kCIInputCenterKey)
            hf.setValue(Double.pi * 0.25, forKey: kCIInputAngleKey)
            hf.setValue(halftoneWidth, forKey: kCIInputWidthKey)
            hf.setValue(0.75, forKey: kCIInputSharpnessKey)
            if let hOut = hf.outputImage?.cropped(to: extent) {
                let hStrength = CGFloat(max(0.0, min(1.0, (params["halftoneStrength"] as? NSNumber)?.doubleValue ?? 0.85)))
                if hStrength >= 0.98 {
                    img = hOut
                } else if let alphaF = CIFilter(name: "CIColorMatrix"),
                          let comp = CIFilter(name: "CISourceOverCompositing") {
                    alphaF.setValue(hOut, forKey: kCIInputImageKey)
                    alphaF.setValue(CIVector(x: 0, y: 0, z: 0, w: hStrength), forKey: "inputAVector")
                    if let fg = alphaF.outputImage {
                        comp.setValue(fg, forKey: kCIInputImageKey)
                        comp.setValue(img, forKey: kCIInputBackgroundImageKey)
                        if let out = comp.outputImage?.cropped(to: extent) { img = out }
                    }
                }
            }
        }
    }

    // 7. Optional 1-frame Negative / Invert Flash on Beat or Snare Hit
    let invertAmt = (params["invertAmount"] as? NSNumber)?.doubleValue ?? 0.0
    if invertAmt > 0.02 {
        if let inv = CIFilter(name: "CIColorInvert") {
            inv.setValue(img, forKey: kCIInputImageKey)
            if let invOut = inv.outputImage?.cropped(to: extent) {
                if invertAmt >= 0.98 {
                    img = invOut
                } else if let alphaF = CIFilter(name: "CIColorMatrix"),
                          let comp = CIFilter(name: "CISourceOverCompositing") {
                    alphaF.setValue(invOut, forKey: kCIInputImageKey)
                    alphaF.setValue(CIVector(x: 0, y: 0, z: 0, w: CGFloat(min(1.0, invertAmt))), forKey: "inputAVector")
                    if let fg = alphaF.outputImage {
                        comp.setValue(fg, forKey: kCIInputImageKey)
                        comp.setValue(img, forKey: kCIInputBackgroundImageKey)
                        if let out = comp.outputImage?.cropped(to: extent) { img = out }
                    }
                }
            }
        }
    }

    var outData = Data(count: w * h * 4)
    outData.withUnsafeMutableBytes { ptr in
        ciContext.render(
            img,
            toBitmap: ptr.baseAddress!,
            rowBytes: w * 4,
            bounds: extent,
            format: .RGBA8,
            colorSpace: cs
        )
    }
    return outData
}

let args = CommandLine.arguments
let mtlDevice = MTLCreateSystemDefaultDevice()

if args.contains("--info") {
    let info: [String: Any] = [
        "ok": true,
        "metal": mtlDevice != nil,
        "device": mtlDevice?.name ?? "CPU_FALLBACK",
        "hasUnifiedMemory": mtlDevice?.hasUnifiedMemory ?? false,
    ]
    if let jd = try? JSONSerialization.data(withJSONObject: info),
       let js = String(data: jd, encoding: .utf8) {
        print(js)
    }
    exit(0)
}

if args.contains("--server") {
    let cs = CGColorSpaceCreateDeviceRGB()
    let ciContext: CIContext
    if let dev = mtlDevice {
        ciContext = CIContext(mtlDevice: dev, options: [.workingColorSpace: cs, .cacheIntermediates: false])
    } else {
        ciContext = CIContext(options: [.workingColorSpace: cs, .cacheIntermediates: false])
    }
    let inFd = FileHandle.standardInput.fileDescriptor
    let outFd = FileHandle.standardOutput.fileDescriptor

    while true {
        guard let lenData = readExact(fd: inFd, count: 4) else { break }
        let hdrLen = Int(lenData.withUnsafeBytes { $0.load(as: UInt32.self).littleEndian })
        if hdrLen <= 0 || hdrLen > 10_000_000 { break }
        guard let hdrData = readExact(fd: inFd, count: hdrLen),
              let hdr = try? JSONSerialization.jsonObject(with: hdrData) as? [String: Any] else {
            break
        }
        let op = hdr["op"] as? String ?? "postfx"
        if op == "quit" { break }

        let w = (hdr["w"] as? NSNumber)?.intValue ?? 0
        let h = (hdr["h"] as? NSNumber)?.intValue ?? 0
        let hasDepth = (hdr["hasDepth"] as? Bool) ?? false
        let hasPaper = (hdr["hasPaper"] as? Bool) ?? false
        let params = (hdr["params"] as? [String: Any]) ?? [:]
        guard w > 0, h > 0 else { break }

        guard let mainRGBA = readExact(fd: inFd, count: w * h * 4) else { break }
        var depthData: Data? = nil
        if hasDepth {
            depthData = readExact(fd: inFd, count: w * h)
            if depthData == nil { break }
        }
        var paperData: Data? = nil
        if hasPaper {
            paperData = readExact(fd: inFd, count: w * h * 3)
            if paperData == nil { break }
        }

        let t0 = DispatchTime.now().uptimeNanoseconds
        let outRGBA = applyPostFX(
            ciContext: ciContext, cs: cs,
            mainRGBA: mainRGBA, depthGray: depthData, paperRGB: paperData,
            w: w, h: h, params: params
        )
        let elapsedMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1_000_000.0
        let status: [String: Any] = ["ok": true, "w": w, "h": h, "ms": round(elapsedMs * 100.0) / 100.0]
        let statusData = (try? JSONSerialization.data(withJSONObject: status)) ?? Data("{\"ok\":true}".utf8)
        var sLenLE = UInt32(statusData.count).littleEndian
        let sLenBytes = withUnsafeBytes(of: &sLenLE) { Data($0) }
        if !writeExact(fd: outFd, data: sLenBytes) || !writeExact(fd: outFd, data: statusData) || !writeExact(fd: outFd, data: outRGBA) {
            break
        }
    }
    exit(0)
}

fputs("Usage: metal_compositor --info | --server\n", stderr)
exit(2)
