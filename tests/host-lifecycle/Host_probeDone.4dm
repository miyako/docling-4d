//%attributes = {"invisible":true}
#DECLARE($result : Object)
Host_asyncDone("shutdown"; $result)
File(Storage.hostAsync.probePath; fk posix path).setText(JSON Stringify(New object("count"; Storage.hostAsync.counts.shutdown; "result"; $result)))
