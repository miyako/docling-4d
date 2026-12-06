//%attributes = {"invisible":true}
// convertAsync callback: runs in the component's job worker. Records the
// summarized result and how many times the callback ran for $tag.
#DECLARE($tag : Text; $result : Object)
var $summary : Object
$summary:=Host_summary($result)
Use (Storage.hostAsync)
	If (Storage.hostAsync.counts[$tag]=Null)
		Storage.hostAsync.counts[$tag]:=0
	End if
	Storage.hostAsync.counts[$tag]:=Storage.hostAsync.counts[$tag]+1
	Storage.hostAsync.results[$tag]:=OB Copy($summary; ck shared; Storage.hostAsync)
End use
