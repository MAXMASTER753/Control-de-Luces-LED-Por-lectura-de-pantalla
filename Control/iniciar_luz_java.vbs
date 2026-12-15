Set shell = CreateObject("WScript.Shell")
exitCode = shell.Run("""" & WScript.Arguments(0) & """ --hidden", 0, True)

If exitCode <> 0 Then
    MsgBox "No se pudo iniciar Luz ambiental. Comprueba que Java y las dependencias esten instalados.", _
        vbExclamation, "Luz ambiental"
End If
