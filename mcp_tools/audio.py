"""Verified audio mappings for ID3 and Vorbis comments."""

from mutagen import MutagenError, id3
from mutagen.apev2 import APEv2, APENoHeaderError
from mutagen.flac import FLAC
from mutagen.mp3 import MP3
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from .boundary import BoundaryError

AUDIO_FORMATS = {
    ".mp3": "MP3", ".ogg": "Ogg Vorbis", ".oga": "Ogg Vorbis",
    ".opus": "Ogg Opus", ".flac": "FLAC",
}
PARSERS = {"MP3": MP3, "Ogg Vorbis": OggVorbis, "Ogg Opus": OggOpus, "FLAC": FLAC}
ID3_FIELDS = {
    "copyright": "TCOP", "creator": "TPE1", "title": "TIT2",
    "description": "TIT3", "date": "TDRC",
}
COMMENT_FIELDS = {
    "copyright": "copyright", "creator": "artist", "title": "title",
    "description": "description", "date": "date",
}


def load(path, file_format):
    try:
        if file_format == "MP3":
            audio = MP3(path, translate=False)
            try:
                extra = APEv2(path)
            except APENoHeaderError:
                extra = None
        else:
            audio = PARSERS[file_format](path)
            extra = None
            if file_format == "FLAC":
                with path.open("rb") as stream:
                    if stream.read(3) == b"ID3":
                        extra = True
        return audio, extra
    except (MutagenError, OSError, ValueError) as exc:
        raise BoundaryError("unreadable", "Mutagen could not validate the audio format.") from exc


def read_audio(path, file_format, fields, observation, summarize):
    audio, extra = load(path, file_format)
    mp3 = file_format == "MP3"
    mapping = ID3_FIELDS if mp3 else COMMENT_FIELDS
    group = "ID3" if mp3 else "VorbisComment"
    result = {}
    for field in fields:
        items = []
        if field == "duration":
            items.append(observation(field, "mutagen", "File.info", "length", audio.info.length, "float"))
        elif field in mapping:
            tag = mapping[field]
            if mp3 and audio.tags:
                frames = audio.tags.getall(tag)
                items.extend(observation(field, "mutagen", group, tag, list(map(str, frame.text)), type(frame).__name__)
                             for frame in frames)
            elif audio.tags and tag in audio.tags:
                items.append(observation(field, "mutagen", group, tag, list(audio.tags[tag]), "list"))
            if field == "copyright" and mp3 and extra is not None and "Copyright" in extra:
                value = extra["Copyright"]
                text = list(value) if value.kind == 0 else None
                items.append(observation(field, "mutagen", "APEv2", "Copyright", text, type(value).__name__))
        else:
            result[field] = {"status": "unsupported", "observations": []}
            continue
        result[field] = summarize(field, items)
        if field == "copyright" and extra is True:
            result[field].update(status="incomplete", observed_status=result[field]["status"])
    return {"status": "ok", "backend": "mutagen", "format": file_format, "fields": result}


def audio_patch(source, file_format, values):
    audio, extra = load(source, file_format)
    mp3 = file_format == "MP3"
    mapping = ID3_FIELDS if mp3 else COMMENT_FIELDS
    selected = {mapping[field]: value for field, value in values.items()}
    tags = audio.tags
    version = tags.version[1] if mp3 and tags is not None else 4
    if extra is not None or (mp3 and tags is not None and (version not in {3, 4} or tags.unknown_frames)):
        raise BoundaryError("unsupported_format", "The audio has an extra or unsupported tag layout.")
    if mp3:
        # Saving a v2 tag also updates/removes any trailing ID3v1 tag.
        with source.open("rb") as stream:
            if source.stat().st_size >= 128:
                stream.seek(-128, 2)
                if stream.read(3) == b"TAG":
                    raise BoundaryError("unsupported_format", "The MP3 also has an ID3v1 tag.")

    def snapshot(file):
        if file.tags is None:
            return {}
        if mp3:
            return {key: repr(frame) for key, frame in file.tags.items() if frame.FrameID not in selected}
        return [(key, value) for key, value in file.tags if key.lower() not in selected]

    untouched = snapshot(audio)

    def edit(staged):
        try:
            target, _ = load(staged, file_format)
            if target.tags is None:
                target.add_tags()
            for tag, value in selected.items():
                if mp3:
                    target.tags.setall(tag, [id3.Frames[tag](encoding=3 if version == 4 else 1, text=[value])])
                else:
                    target.tags[tag] = [value]
            if mp3:
                target.save(v2_version=version, v1=0)
            else:
                target.save()
        except (MutagenError, OSError, ValueError) as exc:
            raise BoundaryError("native_failure", "Mutagen could not write the selected tags.") from exc

    def verify(staged):
        target, updated_extra = load(staged, file_format)
        if updated_extra is not None or snapshot(target) != untouched or target.info.length != audio.info.length:
            raise BoundaryError("readback_mismatch", "Unselected audio properties changed.")
        if mp3 and target.tags.version[1] != version:
            raise BoundaryError("readback_mismatch", "The ID3 version changed.")
        for tag, value in selected.items():
            actual = target.tags[tag].text if mp3 and tag in target.tags else target.tags.get(tag, [])
            if list(actual) != [value]:
                raise BoundaryError("readback_mismatch", "A changed audio field did not match read-back.")

    return selected, verify, edit
