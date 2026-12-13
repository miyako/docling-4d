var $ignored : Integer
var $parameter : Text
var $request; $report; $shutdown : Object
var $requestFile; $statusFile : 4D.File
$shutdown:=cs.docling.Docling.new().terminate(10000)
$ignored:=Get database parameter(User param value; $parameter)
If (Is Windows)
	$requestFile:=File($parameter; fk platform path)
Else
	$requestFile:=File($parameter; fk posix path)
End if
$request:=JSON Parse($requestFile.getText())
If (Is Windows)
	$statusFile:=File($request.status; fk platform path)
Else
	$statusFile:=File($request.status; fk posix path)
End if
If ($statusFile.exists)
	$report:=JSON Parse($statusFile.getText())
	$report.shutdown:=$shutdown
	$statusFile.setText(JSON Stringify($report))
End if
