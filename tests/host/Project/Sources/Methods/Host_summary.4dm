//%attributes = {"invisible":true}
// Report form of a Docling result: identical fields, value described.
#DECLARE($result : Object)->$summary : Object
$summary:=New object("ok"; $result.ok; "stdout"; $result.stdout; "stderr"; $result.stderr)
If ($result.exitCode#Null)
	$summary.exitCode:=$result.exitCode
End if
If ($result.error#Null)
	$summary.error:=$result.error
End if
If ($result.meta#Null)
	$summary.meta:=$result.meta
End if
If ($result.ok=True)
	$summary.value:=Host_value($result.value)
End if
