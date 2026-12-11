"""Frame numbers and timestamps derived from the actual local image file."""
import math
from bisect import bisect_right

from PIL import Image, ImageOps


def timeline(im):
    count = getattr(im,'n_frames',1)
    durations = []
    for frame in range(count):
        im.seek(frame)
        value = im.info.get('duration')
        durations.append(value if isinstance(value,(int,float)) and math.isfinite(value) and value > 0 else None)
    if count == 1 or any(v is None for v in durations):
        return count, None, None
    starts = []; elapsed = 0
    for duration in durations:
        starts.append(elapsed)
        elapsed += duration
    return count, starts, elapsed


def sampled_frames(im, samples):
    count, starts, total = timeline(im)
    if count == 1:
        return [0], None
    if starts is None:
        return sorted({min(count-1,n*count//samples) for n in range(samples)}), None
    indexes = sorted({min(count-1,max(0,bisect_right(starts,total*n/samples)-1)) for n in range(samples)})
    return indexes, starts


def frame_info(path, frame=None):
    with Image.open(path) as im:
        count, starts, _ = timeline(im)
        if frame is not None and (type(frame) is not int or not 0 <= frame < count):
            raise ValueError(f'Frame {frame!r} outside 0..{count-1}')
        return dict(frames=count,frame=frame,
                    seconds=starts[frame]/1000 if frame is not None and starts is not None else None,
                    timing_known=starts is not None,format=im.format,width=im.width,height=im.height)


def frame_image(path, frame=0):
    with Image.open(path) as im:
        im.seek(frame)
        return ImageOps.exif_transpose(im).convert('RGB')
