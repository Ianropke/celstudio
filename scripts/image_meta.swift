import Foundation
import ImageIO

func inspectImageProperties(at path: String) -> [String: Any] {
    let url = URL(fileURLWithPath: path)
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else {
        return ["path": path, "ok": false, "error": "Unable to open image source"]
    }
    guard let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [String: Any] else {
        return ["path": path, "ok": false, "error": "No image properties"]
    }

    var w = (props[kCGImagePropertyPixelWidth as String] as? NSNumber)?.intValue ?? 0
    var h = (props[kCGImagePropertyPixelHeight as String] as? NSNumber)?.intValue ?? 0
    let orient = (props[kCGImagePropertyOrientation as String] as? NSNumber)?.intValue ?? 1
    if orient >= 5 && orient <= 8 {
        swap(&w, &h)
    }

    let exif = props[kCGImagePropertyExifDictionary as String] as? [String: Any]
    let tiff = props[kCGImagePropertyTIFFDictionary as String] as? [String: Any]
    let captureDate = (exif?[kCGImagePropertyExifDateTimeOriginal as String] as? String)
        ?? (exif?[kCGImagePropertyExifDateTimeDigitized as String] as? String)
        ?? (tiff?[kCGImagePropertyTIFFDateTime as String] as? String)

    let make = (tiff?[kCGImagePropertyTIFFMake as String] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
    let model = (tiff?[kCGImagePropertyTIFFModel as String] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)

    var gpsDict: [String: Any]? = nil
    if let gps = props[kCGImagePropertyGPSDictionary as String] as? [String: Any],
       let rawLat = (gps[kCGImagePropertyGPSLatitude as String] as? NSNumber)?.doubleValue,
       let rawLon = (gps[kCGImagePropertyGPSLongitude as String] as? NSNumber)?.doubleValue {
        let latRef = (gps[kCGImagePropertyGPSLatitudeRef as String] as? String ?? "N").uppercased()
        let lonRef = (gps[kCGImagePropertyGPSLongitudeRef as String] as? String ?? "E").uppercased()
        let lat = (latRef == "S" ? -abs(rawLat) : abs(rawLat))
        let lon = (lonRef == "W" ? -abs(rawLon) : abs(rawLon))
        gpsDict = [
            "lat": (lat * 1_000_000.0).rounded() / 1_000_000.0,
            "lon": (lon * 1_000_000.0).rounded() / 1_000_000.0,
        ]
    }

    let orientationLabel: String
    if w > 0 && h > 0 {
        if h > w {
            orientationLabel = "portrait"
        } else if w == h {
            orientationLabel = "square"
        } else {
            orientationLabel = "landscape"
        }
    } else {
        orientationLabel = "unknown"
    }

    var out: [String: Any] = [
        "path": path,
        "ok": true,
        "width": w,
        "height": h,
        "exifOrientation": orient,
        "orientation": orientationLabel,
    ]
    if let cd = captureDate { out["captureDate"] = cd }
    if let mk = make, !mk.isEmpty { out["cameraMake"] = mk }
    if let md = model, !md.isEmpty { out["cameraModel"] = md }
    if let g = gpsDict { out["gps"] = g }
    return out
}

func renderThumbnail(srcPath: String, outPath: String, maxPx: Int) -> Bool {
    let inURL = URL(fileURLWithPath: srcPath)
    let outURL = URL(fileURLWithPath: outPath)
    guard let src = CGImageSourceCreateWithURL(inURL as CFURL, nil) else {
        return false
    }
    let opts: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: max(32, maxPx),
    ]
    guard let cg = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else {
        return false
    }
    guard let dest = CGImageDestinationCreateWithURL(outURL as CFURL, "public.jpeg" as CFString, 1, nil) else {
        return false
    }
    CGImageDestinationAddImage(dest, cg, [kCGImageDestinationLossyCompressionQuality: 0.9] as CFDictionary)
    return CGImageDestinationFinalize(dest)
}

let args = Array(CommandLine.arguments.dropFirst())
if args.isEmpty {
    fputs("Usage: image_meta [--stdin | <path1> ...] | --thumb <src> <out.jpg> <maxPx>\n", stderr)
    exit(2)
}

if args[0] == "--thumb" {
    guard args.count >= 4, let maxPx = Int(args[3]) else {
        fputs("Usage: image_meta --thumb <src> <out.jpg> <maxPx>\n", stderr)
        exit(2)
    }
    let ok = renderThumbnail(srcPath: args[1], outPath: args[2], maxPx: maxPx)
    if !ok {
        fputs("Failed to generate thumbnail for \(args[1])\n", stderr)
        exit(1)
    }
    exit(0)
}

var paths: [String] = []
if args[0] == "--stdin" {
    while let line = readLine() {
        let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty {
            paths.append(trimmed)
        }
    }
} else {
    paths = args
}

let results = paths.map { inspectImageProperties(at: $0) }
do {
    let data = try JSONSerialization.data(withJSONObject: results, options: [])
    if let jsonStr = String(data: data, encoding: .utf8) {
        print(jsonStr)
    }
} catch {
    fputs("JSON encoding error: \(error)\n", stderr)
    exit(1)
}
