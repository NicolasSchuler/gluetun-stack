import Foundation

public struct SpeedSample: Equatable, Sendable {
    public let timestamp: Date
    public let downloadBytesPerSec: Int64
    public let uploadBytesPerSec: Int64

    public init(timestamp: Date = Date(), downloadBytesPerSec: Int64, uploadBytesPerSec: Int64) {
        self.timestamp = timestamp
        self.downloadBytesPerSec = max(downloadBytesPerSec, 0)
        self.uploadBytesPerSec = max(uploadBytesPerSec, 0)
    }
}

/// Strictly in-memory 5-minute rolling speed history buffer (cleared on stop/disconnect/leak).
public struct SpeedHistoryBuffer: Equatable, Sendable {
    public let capacity: Int
    public private(set) var samples: [SpeedSample] = []
    public private(set) var maxRateBytesPerSec: Int64 = 0

    public init(capacity: Int = 150) {
        self.capacity = max(capacity, 2)
    }

    public mutating func append(
        downloadBytesPerSec: Int64,
        uploadBytesPerSec: Int64,
        at timestamp: Date = Date()
    ) {
        let sample = SpeedSample(
            timestamp: timestamp,
            downloadBytesPerSec: downloadBytesPerSec,
            uploadBytesPerSec: uploadBytesPerSec
        )
        let samplePeak = max(sample.downloadBytesPerSec, sample.uploadBytesPerSec)
        samples.append(sample)
        if samplePeak > maxRateBytesPerSec {
            maxRateBytesPerSec = samplePeak
        }
        if samples.count > capacity {
            let overflow = samples.count - capacity
            var evictedPeak: Int64 = 0
            for idx in 0..<overflow {
                let evicted = samples[idx]
                evictedPeak = max(evictedPeak, max(evicted.downloadBytesPerSec, evicted.uploadBytesPerSec))
            }
            samples.removeFirst(overflow)
            if evictedPeak >= maxRateBytesPerSec {
                maxRateBytesPerSec = samples.reduce(0) { acc, item in
                    max(acc, max(item.downloadBytesPerSec, item.uploadBytesPerSec))
                }
            }
        }
    }

    public mutating func clear() {
        samples.removeAll(keepingCapacity: false)
        maxRateBytesPerSec = 0
    }
}
