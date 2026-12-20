library(av)
library(data.table)
library(audio.cohere)
hls_to_wav <- function(url, wav = "output.wav", rendition = "Original",
                       channels = 1, sample_rate = 16000) {
    base   <- dirname(url)
    master <- readLines(url, warn = FALSE)
    media  <- grep(sprintf('TYPE=AUDIO.*NAME="%s"', rendition), master, value = TRUE)
    if (length(media) == 0) stop(sprintf("no audio rendition named '%s'", rendition))
    chunk  <- sub('.*URI="([^"]+)".*', "\\1", media[1])
    
    segs <- readLines(file.path(base, chunk), warn = FALSE)
    segs <- segs[nzchar(segs) & !startsWith(segs, "#")]
    
    aac <- tempfile(fileext = ".aac")
    on.exit(unlink(aac), add = TRUE)
    con <- file(aac, "wb")
    for (s in segs) {
        tmp <- tempfile()
        download.file(file.path(base, s), tmp, mode = "wb", quiet = TRUE)
        writeBin(readBin(tmp, "raw", file.size(tmp)), con)
        unlink(tmp)
    }
    close(con)
    
    av::av_audio_convert(aac, wav, channels = channels, sample_rate = sample_rate, verbose = FALSE)
    wav
}

## Transcription model
model <- cohere("nano", threads = 8)

## Archive
x        <- fread("data/dekamer_archive.csv")
x$wav    <- file.path(getwd(), "data", "audio", sprintf("%s.wav", x$key))
x$doc_id <- x$key 
x$text   <- NA_character_

#x     <- head(x, n = 2)
for(i in seq_len(nrow(x))){
    url <- x$video_hls_url[i]
    wav <- x$wav[i]
    cat(sprintf("%s: %s/%s %s", Sys.time(), i, nrow(x), url), sep = "\n")
    audio_file    <- hls_to_wav(url, wav)
    transcription <- predict(model, audio_file, language = "auto", mode = "clean", verbose = FALSE)
    x$text[i]     <- transcription$text
    file.remove(audio_file)
    saveRDS(x, file = "dekamer.rds")
}

