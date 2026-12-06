//%attributes = {"invisible":true}
// Wait (finite) until the async callback for $tag ran; returns its summary.
#DECLARE($tag : Text; $timeoutMs : Integer)->$summary : Object
var $started : Integer
$started:=Milliseconds
While ((Storage.hostAsync.results[$tag]=Null) & ((Milliseconds-$started)<$timeoutMs))
	DELAY PROCESS(Current process; 15)
End while
If (Storage.hostAsync.results[$tag]#Null)
	$summary:=OB Copy(Storage.hostAsync.results[$tag])
	$summary.callbacks:=Storage.hostAsync.counts[$tag]
Else
	$summary:=New object("ok"; False; "error"; New object("code"; "callback_timeout"; "message"; "The callback did not run in time"))
End if
